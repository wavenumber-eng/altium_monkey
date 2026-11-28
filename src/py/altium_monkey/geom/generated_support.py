"""Runtime conveniences shared by generated Geom Python carriers.

This module contains behavior only. Serialized fields and union membership are
generated from TypeSpec.
"""

from __future__ import annotations

import types
import typing

from altium_monkey._generated_codecs import GeneratedJsonModelBase


class GeneratedGeomModel(GeneratedJsonModelBase):
    """Small JSON convenience surface for generated composed values."""


def generated_union_members(alias: object) -> tuple[type[object], ...]:
    """Return concrete members from a generated TypeSpec union alias."""

    value = getattr(alias, "__value__", alias)
    if typing.get_origin(value) is typing.Annotated:
        value = typing.get_args(value)[0]
    members: list[type[object]] = []
    for member in typing.get_args(value):
        if hasattr(member, "__value__"):
            members.extend(generated_union_members(member))
        elif isinstance(member, type):
            members.append(member)
    if not members and isinstance(value, type):
        members.append(value)
    return tuple(members)


def generated_literal_values(alias: object) -> tuple[str, ...]:
    """Return string values from a generated TypeSpec literal union alias."""

    value = getattr(alias, "__value__", alias)
    if typing.get_origin(value) is typing.Annotated:
        value = typing.get_args(value)[0]
    if typing.get_origin(value) not in {typing.Literal, types.UnionType}:
        return ()
    return tuple(item for item in typing.get_args(value) if isinstance(item, str))


__all__ = (
    "GeneratedGeomModel",
    "generated_literal_values",
    "generated_union_members",
)
