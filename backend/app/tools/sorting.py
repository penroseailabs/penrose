"""The sorter's tool: which of the user's categories each chat goes under, and the categories it makes for a subject
several chats share (runtime/sorting.py)."""

from typing import Literal

from pydantic import BaseModel, Field

from ..categories import GLYPHS, HUES
from .base import Tool


class Filed(BaseModel):
    n: int = Field(description="The chat's `n`, as listed in `chats`.")
    category: str = Field(
        description="The name of the category it goes under, exactly as listed in `categories` or in your "
        "`new_categories`. Its current `category` to leave it where it is; empty when none fits a chat that has none.",
    )


class NewCategory(BaseModel):
    name: str = Field(description="Short, as the user would say it: one to three words, at most 24 characters "
                      "('Japan trip', 'Kitchen remodel').")
    glyph: str = Field(description=f"Its icon, one of: {', '.join(GLYPHS)}.")
    hue: str = Field(description=f"Its colour, one of: {', '.join(HUES)}; one the categories around it do not use.")
    about: str = Field(description="What belongs there, in a sentence, as for the listed categories.")


class FileChats(Tool):
    """File each listed chat under one of the user's categories, or under a new one you make for a subject several
    of them share."""

    tool: Literal["file_chats"] = "file_chats"
    filed: list[Filed] = Field(description="One entry for each chat in `chats`.")
    new_categories: list[NewCategory] = Field(
        default_factory=list,
        description="Categories to make, each for one particular thing several chats are about that the list only "
        "covers broadly. Made only when at least two chats of `filed` go under it. Usually empty.",
    )
