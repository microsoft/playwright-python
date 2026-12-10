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

"""Python only: the links that ChannelOwner._dispose() makes weak.

CPython frees an object when its reference count is zero. An object in a reference
cycle is not freed then: it waits for the cyclic garbage collector, and an object as
old as its page waits for a full collection. The objects of the client are in such
cycles, as the JavaScript objects are, where a cycle costs nothing:

- ChannelOwner._channel and Channel._object;
- the implementation object and its API object (_impl_to_api_mapping.py);
- a field that refers to an object created after its owner (a back link), and the
  field of that object that refers to the owner: Request._response and
  Response._request.

While the connection has an object, all these links are strong. dispose_links() is
the last step of ChannelOwner._dispose(). After it, a strong link between
implementation objects goes only from a later object to an earlier one, as the links
of an initializer do. Such links do not make a cycle:

- _parent is cleared;
- _channel is weak, and the object makes a new channel when the old one is gone. A
  disposed object gets no events, and a channel has no other state;
- the link to the API object is weak;
- each field in _back_links is weak. The API object keeps the targets alive, so an
  object that the user code holds answers as before. A back link whose target is
  gone raises.

The rule for a new field is in section 14 of AGENTS.md in this directory.
"""

import weakref
from typing import Any, Callable, Dict, List, Optional, Tuple

from playwright._impl._errors import Error, TargetClosedError

API_ATTR = "_pw_api_instance_"
# What a disposed object has in the place of its strong links.
_WEAK_API_ATTR = "_pw_weak_api_instance_"
_WEAK_CHANNEL_ATTR = "_pw_weak_channel_"
_WEAK_LINKS_ATTR = "_pw_weak_links_"
# On an API object: the targets of the back links of its disposed object.
_KEEP_ALIVE_ATTR = "_pw_keep_alive_"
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
    """A field in _back_links. A non-data descriptor, as _ChannelField."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __get__(self, obj: Any, objtype: Any = None) -> Any:
        if obj is None:
            return self
        links = obj.__dict__.get(_WEAK_LINKS_ATTR)
        if links is None or self._name not in links:
            raise _no_attribute(obj, self._name)
        ref = links[self._name]
        if ref is None:
            return None
        target = ref()
        if target is None:
            # Nothing kept the target after it was disposed.
            if obj._was_collected:
                raise Error(
                    "The object has been collected to prevent unbounded heap growth."
                )
            raise TargetClosedError()
        return target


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


def dispose_links(owner: Any) -> None:
    """The last step of ChannelOwner._dispose()."""
    fields = owner.__dict__
    if _WEAK_LINKS_ATTR in fields:
        return
    cls = type(owner)
    owner._parent = None

    channel = fields.get("_channel")
    for name in getattr(cls, _CHANNEL_FIELDS_ATTR):
        fields.pop(name, None)
    if channel is not None:
        fields[_WEAK_CHANNEL_ATTR] = weakref.ref(channel)

    links: Dict[str, Optional["weakref.ref[Any]"]] = {}
    targets: List[Any] = []
    for name in getattr(cls, _BACK_LINKS_ATTR):
        target = fields.get(name)
        if target is None:
            if name in fields:
                del fields[name]
                links[name] = None
            continue
        try:
            links[name] = weakref.ref(target)
        except TypeError:
            # A value that cannot have a weak reference stays a strong link.
            continue
        del fields[name]
        targets.append(target)
    fields[_WEAK_LINKS_ATTR] = links

    api_instance = fields.pop(API_ATTR, None)
    if api_instance is not None:
        fields[_WEAK_API_ATTR] = weakref.ref(api_instance)
        if targets:
            setattr(api_instance, _KEEP_ALIVE_ATTR, targets)


def api_instance_for(impl_obj: Any, create: Callable[[Any], Any]) -> Any:
    """The API object of an implementation object: the one that it has, or a new
    one from create()."""
    api_instance = getattr(impl_obj, API_ATTR, None)
    if api_instance is not None:
        return api_instance
    links = getattr(impl_obj, _WEAK_LINKS_ATTR, None)
    if links is None:
        api_instance = create(impl_obj)
        setattr(impl_obj, API_ATTR, api_instance)
        return api_instance
    # A disposed object.
    ref = getattr(impl_obj, _WEAK_API_ATTR, None)
    api_instance = ref() if ref is not None else None
    if api_instance is None:
        api_instance = create(impl_obj)
        setattr(impl_obj, _WEAK_API_ATTR, weakref.ref(api_instance))
        targets = [link() for link in links.values() if link is not None]
        targets = [target for target in targets if target is not None]
        if targets:
            setattr(api_instance, _KEEP_ALIVE_ATTR, targets)
    return api_instance
