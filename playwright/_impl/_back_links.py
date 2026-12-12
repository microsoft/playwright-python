# Copyright (c) Microsoft Corporation.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Python only: the links that are weak, so that reference counting frees the objects.

CPython frees an object when its reference count is zero. An object in a reference
cycle is not freed then: it waits for the cyclic garbage collector, and an object as
old as its page waits for a full collection. The objects of the client are in such
cycles, as the JavaScript objects are, where a cycle costs nothing.

The rule is containment, and the tree is the one that the server sends. The
dispatchers of the server are a tree: a BrowserType has its browsers, a Browser its
contexts, a BrowserContext its pages, a Page its frames, workers and requests, a
Request its response and its routes. The server names the parent of each object when
it creates the object, and ChannelOwner._parent records it. So the client has the
same tree.

- A link from a ChannelOwner to an object inside it (a child, a child of a child) is
  a forward link, and it is strong: Page._frames, Request._response.
- Every other link from a ChannelOwner to a ChannelOwner is weak after the object is
  disposed: a link to its parent or to an object above it (Frame._page,
  Response._request), to an object next to it (Request._redirected_to,
  Frame._child_frames, Playwright.chromium), to an object of another connection.

No class names these links. dispose_links() is the last step of
ChannelOwner._dispose(). It reads the fields of the object, and it finds each link
and its direction from the parents of the target. A field that is a list, a set or
a dict with None values is one link when all its items are. When the initializer has
the channel of a target, that entry goes away. The same step clears _parent, and
makes the links to the channel and to the API object weak; the object makes a new
channel when the old one is gone. A disposed object gets no events, and a channel
has no other state.

A helper is an object that a ChannelOwner creates for itself and keeps (a Keyboard,
a Clock). It is not a ChannelOwner, so it is not in the tree, and it is never
disposed. The back_links() decorator names the fields that refer to the object that
has it, and they are weak from the start. In the tree, a helper is where the object
that has it is: Page.keyboard is a forward link, and APIRequestContext._request, a
link to the helper of the Playwright object, is not.

An object that is not a ChannelOwner refers to its API object with a weak reference
from the start. Such an object that no ChannelOwner keeps (a Locator, a
ConsoleMessage) needs nothing more: its links are strong, and it is free when the
user code drops it.

A weak link whose target is gone raises. That does not happen to the user code: an
API object keeps the objects that the weak links of its object lead to, so an object
that the user code holds answers as before. A listener of the object that is still
running when the object is disposed keeps them alive too.

The rule for a new class is in section 14 of AGENTS.md in this directory.
"""

import weakref
from typing import Any, Callable, Dict, List, Optional, Tuple, Type, TypeVar, Union

from playwright._impl._errors import Error, TargetClosedError

T = TypeVar("T")

API_ATTR = "_pw_api_instance_"
# What a disposed object has in the place of its strong links.
_WEAK_API_ATTR = "_pw_weak_api_instance_"
_WEAK_CHANNEL_ATTR = "_pw_weak_channel_"
_WEAK_LINKS_ATTR = "_pw_weak_links_"
_WEAK_PARENT_ATTR = "_pw_weak_parent_"
# On a helper: the weak reference of a field that back_links() names.
_WEAK_FIELD_PREFIX = "_pw_weak_"
# On an API object, a task or a greenlet: the objects that it keeps alive.
_KEEP_ALIVE_ATTR = "_pw_keep_alive_"
# On a channel: the greenlets of its listeners that are suspended in a sync call.
_SUSPENDED_ATTR = "_pw_suspended_listeners_"
# On a class: what its instances are for the links. _OWNER for ChannelOwner,
# _CHANNEL for Channel, _HELPER for a class with back_links().
_KIND_ATTR = "_pw_link_kind_"
_NOT_A_LINK = 0
_OWNER = 1
_HELPER = 2
_CHANNEL = 3
_COLLECTION = 4
# On a helper class: the names that back_links() got.
_BACK_LINKS_ATTR = "_pw_back_links_"

# The kind of each type that was the type of a field. dispose_links() reads every
# field of an object, and most fields are not links: this makes the test one lookup.
_kinds: Dict[type, int] = {}
_MAX_KINDS = 1000


class _ChannelField:
    """A field that holds the channel of its object. A non-data descriptor: Python
    reads the attribute of the instance while it is there, and calls __get__() only
    after dispose_links() removed it."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __get__(self, obj: Any, objtype: Any = None) -> Any:
        if obj is None:
            return self
        fields = obj.__dict__
        if _WEAK_LINKS_ATTR not in fields:
            raise _no_attribute(obj, self._name)
        ref = fields.get(_WEAK_CHANNEL_ATTR)
        channel = ref() if ref is not None else None
        if channel is None:
            channel = obj._create_channel()
            fields[_WEAK_CHANNEL_ATTR] = weakref.ref(channel)
        return channel


class _BackLink:
    """A field of a ChannelOwner that dispose_links() made weak. A non-data
    descriptor, as _ChannelField."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __get__(self, obj: Any, objtype: Any = None) -> Any:
        if obj is None:
            return self
        links = obj.__dict__.get(_WEAK_LINKS_ATTR)
        if links is None or self._name not in links:
            raise _no_attribute(obj, self._name)
        link = links[self._name]
        if isinstance(link, _WeakCollection):
            targets = [ref() for ref in link.refs]
            if any(target is None for target in targets):
                raise _gone(obj)
            if link.kind is dict:
                return dict.fromkeys(targets)
            return link.kind(targets)
        target = link()
        if target is None:
            raise _gone(obj)
        return target


class _WeakField:
    """A field that back_links() names, in a helper. A data descriptor: the field
    is a weak reference from the start."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._slot = _WEAK_FIELD_PREFIX + name

    def __get__(self, obj: Any, objtype: Any = None) -> Any:
        if obj is None:
            return self
        try:
            ref = getattr(obj, self._slot)
        except AttributeError:
            raise _no_attribute(obj, self._name) from None
        if ref is None:
            return None
        target = ref()
        if target is None:
            raise TargetClosedError()
        return target

    def __set__(self, obj: Any, value: Any) -> None:
        setattr(obj, self._slot, None if value is None else weakref.ref(value))


class _WeakCollection:
    """The weak form of a list, a set or a dict with None values."""

    def __init__(self, kind: type, refs: Tuple["weakref.ref[Any]", ...]) -> None:
        self.kind = kind
        self.refs = refs


_WeakLink = Union["weakref.ref[Any]", _WeakCollection]


def _weak_link(value: Any) -> Optional[Tuple[_WeakLink, List[Any]]]:
    """The weak form of the value of a link, and its targets. None when the value
    cannot have a weak form; it stays a strong link then."""
    try:
        if isinstance(value, (dict, list, set)):
            targets = list(value)
            return (
                _WeakCollection(type(value), tuple(weakref.ref(t) for t in targets)),
                targets,
            )
        return weakref.ref(value), [value]
    except TypeError:
        return None


def _gone(obj: Any) -> Exception:
    # Nothing kept the target of the link after it was disposed.
    if obj._was_collected:
        return Error("The object has been collected to prevent unbounded heap growth.")
    return TargetClosedError()


def _no_attribute(obj: Any, name: str) -> AttributeError:
    return AttributeError(f"'{type(obj).__name__}' object has no attribute '{name}'")


def install_channel_owner(owner_class: type, channel_class: type) -> None:
    """Marks the ChannelOwner class and the Channel class, and installs the
    descriptor of ChannelOwner._channel."""
    setattr(owner_class, _KIND_ATTR, _OWNER)
    setattr(owner_class, "_channel", _ChannelField("_channel"))
    setattr(channel_class, _KIND_ATTR, _CHANNEL)


def _install(cls: type, name: str, descriptor: type) -> bool:
    """Gives the class the descriptor that reads the field `name` after
    dispose_links() removed it from an instance. A field has no descriptor until
    the first time that it is a weak link. False when the class has another
    attribute with this name; the field stays a strong link then."""
    for base in cls.__mro__:
        if name in base.__dict__:
            return type(base.__dict__[name]) is descriptor
    setattr(cls, name, descriptor(name))
    return True


def back_links(*names: str) -> Callable[[Type[T]], Type[T]]:
    """Names the back links of a helper: the fields that refer to the ChannelOwner
    that has it."""

    def decorate(cls: Type[T]) -> Type[T]:
        for name in names:
            setattr(cls, name, _WeakField(name))
        setattr(cls, _BACK_LINKS_ATTR, (*getattr(cls, _BACK_LINKS_ATTR, ()), *names))
        setattr(cls, _KIND_ATTR, _HELPER)
        return cls

    return decorate


def _kind(value: Any) -> int:
    cls = type(value)
    kind = _kinds.get(cls)
    if kind is None:
        if cls is dict or cls is list or cls is set:
            kind = _COLLECTION
        else:
            kind = getattr(cls, _KIND_ATTR, _NOT_A_LINK)
        if len(_kinds) >= _MAX_KINDS:
            _kinds.clear()
        _kinds[cls] = kind
    return kind


def _is_inside(obj: Any, owner: Any) -> bool:
    """True when the ChannelOwner obj is in the tree under owner."""
    while True:
        fields = obj.__dict__
        parent = fields.get("_parent")
        if parent is None:
            # A disposed object, or the root.
            ref = fields.get(_WEAK_PARENT_ATTR)
            parent = ref() if ref is not None else None
            if parent is None:
                return False
        if parent is owner:
            return True
        obj = parent


def _back_link_targets(helper: Any) -> List[Any]:
    """The objects that the back links of a helper refer to."""
    targets: List[Any] = []
    fields = helper.__dict__
    for name in getattr(type(helper), _BACK_LINKS_ATTR, ()):
        ref = fields.get(_WEAK_FIELD_PREFIX + name)
        target = ref() if ref is not None else None
        if target is not None:
            targets.append(target)
    return targets


def _leads_out(value: Any, kind: int, owner: Any) -> bool:
    """True when value is a ChannelOwner that is not inside owner, or a helper of an
    object that is not owner and not inside it."""
    if kind == _OWNER:
        return value is owner or not _is_inside(value, owner)
    if kind == _HELPER:
        for target in _back_link_targets(value):
            if target is owner:
                return False
            if _kind(target) == _OWNER and _is_inside(target, owner):
                return False
        return True
    return False


def _all_lead_out(value: Any, owner: Any) -> bool:
    """True for a list, a set or a dict with None values that is not empty, when
    each item leads out of owner."""
    if not value:
        return False
    if type(value) is dict:
        for item, item_value in value.items():
            if item_value is not None or not _leads_out(item, _kind(item), owner):
                return False
        return True
    for item in value:
        if not _leads_out(item, _kind(item), owner):
            return False
    return True


def _links_out(
    owner: Any, channel: Any = None, channel_names: Optional[List[str]] = None
) -> List[Tuple[str, Any]]:
    """The fields of a ChannelOwner that are links, and that lead out of it. With
    channel_names, also adds to it the names of the fields that hold `channel`."""
    found: List[Tuple[str, Any]] = []
    kinds = _kinds
    for name, value in owner.__dict__.items():
        try:
            kind = kinds[type(value)]
        except KeyError:
            kind = _kind(value)
        if kind == _NOT_A_LINK:
            continue
        if kind == _CHANNEL:
            if channel_names is not None and value is channel:
                channel_names.append(name)
        elif name == "_parent":
            continue
        elif kind == _COLLECTION:
            if value and _all_lead_out(value, owner):
                found.append((name, value))
        elif _leads_out(value, kind, owner):
            found.append((name, value))
    return found


def _targets(obj: Any) -> List[Any]:
    """The objects that the weak links of obj lead to, and the objects of the
    channels in its initializer. The weak links of a ChannelOwner that is not
    disposed are the links that dispose_links() will make weak."""
    targets: List[Any] = []
    fields = getattr(obj, "__dict__", None)
    if fields is None:
        return targets
    if _kind(obj) == _OWNER:
        links = fields.get(_WEAK_LINKS_ATTR)
        if links is None:
            for _, value in _links_out(obj):
                if _kind(value) == _COLLECTION:
                    targets.extend(value)
                else:
                    targets.append(value)
        else:
            for link in links.values():
                refs = link.refs if isinstance(link, _WeakCollection) else (link,)
                for ref in refs:
                    target = ref()
                    if target is not None:
                        targets.append(target)
    else:
        # A helper, or an object that no ChannelOwner keeps: its back links, and
        # the ChannelOwners in its fields.
        targets.extend(_back_link_targets(obj))
        for value in fields.values():
            if _kind(value) == _OWNER:
                targets.append(value)
    initializer = fields.get("_initializer")
    if isinstance(initializer, dict):
        for value in initializer.values():
            target = getattr(value, "_object", None)
            if target is not None:
                targets.append(target)
    return targets


def _objects_above(obj: Any) -> List[Any]:
    """All the objects that the weak links of obj lead to, and their weak links."""
    found: List[Any] = []
    seen = {id(obj)}
    todo = [obj]
    while todo:
        for target in _targets(todo.pop()):
            if id(target) not in seen:
                seen.add(id(target))
                found.append(target)
                todo.append(target)
    return found


def _running_listeners(owner: Any, channel: Any) -> List[Any]:
    """The listeners of an object that did not return yet: the tasks of async
    listeners, and the greenlets of listeners that are suspended in a sync call."""
    running: List[Any] = []
    for emitter in (owner, channel):
        pending = getattr(emitter, "_pending_handlers", None)
        if pending:
            for futures in pending.values():
                running.extend(futures)
        suspended = getattr(emitter, _SUSPENDED_ATTR, None)
        if suspended:
            running.extend(g for g in suspended if not g.dead)
    return running


def listener_is_suspended(channel: Any, listener_greenlet: Any) -> None:
    """Under the sync API: the greenlet of a listener of the channel did not finish;
    it waits in a sync call."""
    suspended = [g for g in getattr(channel, _SUSPENDED_ATTR, ()) if not g.dead]
    suspended.append(listener_greenlet)
    setattr(channel, _SUSPENDED_ATTR, suspended)


def dispose_links(owner: Any) -> None:
    """The last step of ChannelOwner._dispose()."""
    fields = owner.__dict__
    if _WEAK_LINKS_ATTR in fields:
        return
    cls = type(owner)
    channel = fields.get("_channel")
    running = _running_listeners(owner, channel)

    links: Dict[str, _WeakLink] = {}
    targets: List[Any] = []
    # _channel, and a second name of it (ElementHandle._element_channel).
    channel_names: List[str] = []
    for name, value in _links_out(owner, channel, channel_names):
        weak = _weak_link(value)
        if weak is None or not _install(cls, name, _BackLink):
            continue
        del fields[name]
        links[name] = weak[0]
        targets.extend(weak[1])

    # The objects that have this one in their fields find it by its parent.
    parent = fields.get("_parent")
    if parent is not None:
        fields[_WEAK_PARENT_ATTR] = weakref.ref(parent)
        fields["_parent"] = None

    if channel is not None:
        for name in channel_names:
            if _install(cls, name, _ChannelField):
                del fields[name]
        fields[_WEAK_CHANNEL_ATTR] = weakref.ref(channel)

    fields[_WEAK_LINKS_ATTR] = links
    # The initializer has the channel of a target (the request of a response). A
    # channel refers to its object.
    initializer = fields.get("_initializer")
    if targets and isinstance(initializer, dict):
        for key, value in list(initializer.items()):
            channel_object = getattr(value, "_object", None)
            if channel_object is not None and any(
                channel_object is target for target in targets
            ):
                del initializer[key]

    api_instance = None
    if API_ATTR in fields:
        api_ref = weakref.ref(fields.pop(API_ATTR))
        fields[_WEAK_API_ATTR] = api_ref
        # The API object is alive now only when something else has it.
        api_instance = api_ref()
    # The user code that has the API object, and a listener that is running, read
    # the weak links after this step. `targets` keeps the first ones until here.
    if api_instance is not None or running:
        above = _objects_above(owner)
        if above:
            if api_instance is not None:
                setattr(api_instance, _KEEP_ALIVE_ATTR, above)
            for listener in running:
                try:
                    setattr(listener, _KEEP_ALIVE_ATTR, above)
                except AttributeError:
                    pass
    del targets


def api_instance_for(
    impl_obj: Any, create: Callable[[Any], Any], from_impl: Callable[[Any], Any]
) -> Any:
    """The API object of an implementation object: the one that it has, or a new
    one from create(). from_impl() gives the API object of another object."""
    # A ChannelOwner that the connection has.
    api_instance = getattr(impl_obj, API_ATTR, None)
    if api_instance is not None:
        return api_instance
    # A disposed ChannelOwner, or an object that is not a ChannelOwner.
    ref = getattr(impl_obj, _WEAK_API_ATTR, None)
    api_instance = ref() if ref is not None else None
    if api_instance is not None:
        return api_instance
    api_instance = create(impl_obj)
    disposed = getattr(impl_obj, _WEAK_LINKS_ATTR, None) is not None
    if not disposed and _kind(impl_obj) == _OWNER:
        setattr(impl_obj, API_ATTR, api_instance)
        return api_instance
    setattr(impl_obj, _WEAK_API_ATTR, weakref.ref(api_instance))
    if disposed:
        above = _objects_above(impl_obj)
    else:
        # The API objects of the targets: each one keeps what the weak links of
        # its object lead to, from its dispose on.
        above = [from_impl(target) for target in _targets(impl_obj)]
    if above:
        setattr(api_instance, _KEEP_ALIVE_ATTR, above)
    return api_instance


def weak_listener(obj: Any, listener: Callable[..., Any]) -> Callable[..., Any]:
    """A listener for an event of obj itself, that calls listener(obj, *args). It
    refers to obj with a weak reference: obj has the listener, so with a strong
    reference obj would refer to itself, a reference cycle."""
    ref = weakref.ref(obj)

    def weak(*args: Any) -> Any:
        target = ref()
        if target is not None:
            return listener(target, *args)
        return None

    return weak
