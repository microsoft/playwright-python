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

The rule is containment. The dispatchers of the server are a tree: a BrowserType has
its browsers, a Browser its contexts, a BrowserContext its pages, a Page its frames,
workers and requests, a Request its response and its routes. A link from an object to
what it contains is a forward link, and it is strong. A link from an object to its
container, or to an object above the container, is a back link, and it is weak:

- A ChannelOwner names its back links in _back_links (Frame._page,
  Page._browser_context, Response._request). While the connection has the object,
  they are strong. dispose_links() is the last step of ChannelOwner._dispose(), and
  makes them weak. When the initializer has the channel of a target, that entry goes
  away. The same step clears _parent, and makes the links to the channel and to the
  API object weak; the object makes a new channel when the old one is gone. A
  disposed object gets no events, and a channel has no other state.
- An object that is not a ChannelOwner (a Locator, a Keyboard) is never disposed.
  The back_links() decorator names its back links, and they are weak from the start.
  Such an object also refers to its API object with a weak reference from the start.

Two objects of one container can refer to each other (a request and the next request
of a redirect, a frame and its child frames). The link that comes from the initializer
is the forward link, and the other one is a back link.

A back link whose target is gone raises. That does not happen to the user code: an
API object keeps the objects above its object alive, so an object that the user code
holds answers as before. A listener of the object that is still running when the
object is disposed keeps them alive too.

The rule for a new field is in section 14 of AGENTS.md in this directory.
"""

import weakref
from typing import Any, Callable, Dict, List, Tuple, Type, TypeVar, Union

from playwright._impl._errors import Error, TargetClosedError

T = TypeVar("T")

API_ATTR = "_pw_api_instance_"
# What a disposed object has in the place of its strong links.
_WEAK_API_ATTR = "_pw_weak_api_instance_"
_WEAK_CHANNEL_ATTR = "_pw_weak_channel_"
_WEAK_LINKS_ATTR = "_pw_weak_links_"
# On an API object, a task or a greenlet: the objects above its object.
_KEEP_ALIVE_ATTR = "_pw_keep_alive_"
# On a channel: the greenlets of its listeners that are suspended in a sync call.
_SUSPENDED_ATTR = "_pw_suspended_listeners_"
# On a class: the names in _channel_fields and _back_links of the class and its bases.
_CHANNEL_FIELDS_ATTR = "_pw_channel_fields_"
_BACK_LINKS_ATTR = "_pw_back_links_"


class _ChannelField:
    """A field in _channel_fields. A non-data descriptor: Python reads the attribute
    of the instance while it is there, and calls __get__() only after dispose_links()
    removed it."""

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
    """A field in _back_links of a ChannelOwner. A non-data descriptor, as
    _ChannelField."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __get__(self, obj: Any, objtype: Any = None) -> Any:
        if obj is None:
            return self
        links = obj.__dict__.get(_WEAK_LINKS_ATTR)
        if links is None or self._name not in links:
            raise _no_attribute(obj, self._name)
        link = links[self._name]
        if link is None:
            return None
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
    """A field that back_links() names, in a class that is not a ChannelOwner. A data
    descriptor: the field is a weak reference from the start."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._slot = "_pw_weak_" + name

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


_WeakLink = Union["weakref.ref[Any]", _WeakCollection, None]


def _weak_link(value: Any) -> Tuple[bool, _WeakLink, List[Any]]:
    """The weak form of the value of a back link, and its targets. The first item is
    False when the value cannot have a weak form; it stays a strong link then."""
    try:
        if value is None:
            return True, None, []
        if isinstance(value, dict) and any(v is not None for v in value.values()):
            return False, None, []
        if isinstance(value, (dict, list, set)):
            targets = list(value)
            return (
                True,
                _WeakCollection(type(value), tuple(weakref.ref(t) for t in targets)),
                targets,
            )
        return True, weakref.ref(value), [value]
    except TypeError:
        return False, None, []


def _gone(obj: Any) -> Exception:
    # Nothing kept the target of the link after it was disposed.
    if obj._was_collected:
        return Error("The object has been collected to prevent unbounded heap growth.")
    return TargetClosedError()


def _no_attribute(obj: Any, name: str) -> AttributeError:
    return AttributeError(f"'{type(obj).__name__}' object has no attribute '{name}'")


def install_links(cls: type) -> None:
    """Installs the descriptors of the fields that a ChannelOwner class names in
    _channel_fields and _back_links."""
    for name in cls.__dict__.get("_channel_fields", ()):
        setattr(cls, name, _ChannelField(name))
    for name in cls.__dict__.get("_back_links", ()):
        setattr(cls, name, _BackLink(name))
    setattr(cls, _CHANNEL_FIELDS_ATTR, _names_of(cls, "_channel_fields"))
    setattr(cls, _BACK_LINKS_ATTR, _names_of(cls, "_back_links"))


def _names_of(cls: type, attribute: str) -> Tuple[str, ...]:
    names: Dict[str, None] = {}
    for base in reversed(cls.__mro__):
        for name in base.__dict__.get(attribute, ()):
            names[name] = None
    return tuple(names)


def back_links(*names: str) -> Callable[[Type[T]], Type[T]]:
    """Names the back links of a class that is not a ChannelOwner: the fields that
    refer to the object that has this one, or to the ChannelOwner that it works
    for."""

    def decorate(cls: Type[T]) -> Type[T]:
        for name in names:
            setattr(cls, name, _WeakField(name))
        setattr(cls, _BACK_LINKS_ATTR, (*getattr(cls, _BACK_LINKS_ATTR, ()), *names))
        return cls

    return decorate


def _targets(obj: Any) -> List[Any]:
    """The objects that obj refers to with its back links, and the objects of the
    channels in its initializer. Their back links lead to the objects above obj."""
    targets: List[Any] = []
    for name in getattr(type(obj), _BACK_LINKS_ATTR, ()):
        try:
            value = getattr(obj, name)
        except Exception:
            # Not set, or gone.
            continue
        if isinstance(value, (dict, list, set)):
            targets.extend(value)
        elif value is not None:
            targets.append(value)
    initializer = getattr(obj, "_initializer", None)
    if isinstance(initializer, dict):
        for value in initializer.values():
            target = getattr(value, "_object", None)
            if target is not None:
                targets.append(target)
    return targets


def _objects_above(obj: Any) -> List[Any]:
    """All the objects that the back links of obj lead to."""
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

    owner._parent = None

    for name in getattr(cls, _CHANNEL_FIELDS_ATTR):
        fields.pop(name, None)
    if channel is not None:
        fields[_WEAK_CHANNEL_ATTR] = weakref.ref(channel)

    links: Dict[str, _WeakLink] = {}
    targets: List[Any] = []
    for name in getattr(cls, _BACK_LINKS_ATTR):
        if name not in fields:
            continue
        ok, link, link_targets = _weak_link(fields[name])
        if not ok:
            continue
        del fields[name]
        links[name] = link
        targets.extend(link_targets)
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
    # the back links after this step. `targets` keeps the first ones until here.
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
    if not disposed and hasattr(type(impl_obj), _CHANNEL_FIELDS_ATTR):
        setattr(impl_obj, API_ATTR, api_instance)
        return api_instance
    setattr(impl_obj, _WEAK_API_ATTR, weakref.ref(api_instance))
    if disposed:
        above = _objects_above(impl_obj)
    else:
        # The API objects of the targets: each one keeps what is above its object,
        # from its dispose on.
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
