"""The categories the chat list is sorted into (app/categories.py): listing them, and the user's own changes to them.

The list also reaches every screen with the other updates (api/updates.py `categories`): each change here tells the
update stream, as the For you list's actions do (api/foryou.py), and it reads the list again.
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import categories
from . import common, updates

router = APIRouter(prefix="/api/categories")

NAME_CHARS, ABOUT_CHARS = categories.NAME_CHARS, categories.ABOUT_CHARS


class CategoryInput(BaseModel):
    name: str = Field(max_length=200)  # trimmed, then held to NAME_CHARS (named)
    glyph: str
    hue: str
    about: str = Field(default="", max_length=ABOUT_CHARS)


class CategoryChange(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    glyph: str | None = None
    hue: str | None = None
    about: str | None = Field(default=None, max_length=ABOUT_CHARS)
    position: int | None = None


def named(db, name, other=None):
    """`name` trimmed, checked: 1 to NAME_CHARS characters (422) and no other category's, whatever its case (409)."""
    name = categories.tidy(name)
    if not 1 <= len(name) <= NAME_CHARS:
        raise HTTPException(422, f"A category's name is 1 to {NAME_CHARS} characters")
    if categories.named(db, name, other):
        raise HTTPException(409, f"There is already a category called {name}")
    return name


def looks(glyph=None, hue=None):
    """422 unless the icon and the colour are ones the window draws."""
    if glyph is not None and glyph not in categories.GLYPHS:
        raise HTTPException(422, f"Unknown glyph {glyph!r}: one of {', '.join(categories.GLYPHS)}")
    if hue is not None and hue not in categories.HUES:
        raise HTTPException(422, f"Unknown hue {hue!r}: one of {', '.join(categories.HUES)}")


def row(db, category_id):
    found = db.execute(f"SELECT {','.join(categories.FIELDS)} FROM categories WHERE id=?", (category_id,)).fetchone()
    if not found:
        raise HTTPException(404, "Category not found")
    return dict(found)


@router.get("")
def list_categories():
    return common.store.categories()


@router.post("", status_code=201)
def create(body: CategoryInput):
    looks(body.glyph, body.hue)
    with common.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        name = named(db, body.name)
        category_id = categories.add(db, name, body.glyph, body.hue, body.about.strip(), categories.USER)
        categories.look_again(db)  # a chat penrose filed, or found nothing for, may fit the new one better
        created = row(db, category_id)
    updates.changed()
    return created


@router.patch("/{category_id}")
def change(category_id: str, body: CategoryChange):
    looks(body.glyph, body.hue)
    with common.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        before = row(db, category_id)
        fields = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
        if "name" in fields:
            fields["name"] = named(db, fields["name"], category_id)
        if "about" in fields:
            fields["about"] = fields["about"].strip()
        if fields:
            db.execute(f"UPDATE categories SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                       (*fields.values(), category_id))
        if any(k in fields and fields[k] != before[k] for k in ("name", "about")):
            # What it is for changed: it is the user's now, and the chats penrose filed are looked at again.
            db.execute("UPDATE categories SET made_by=? WHERE id=?", (categories.USER, category_id))
            categories.look_again(db)
        now = row(db, category_id)
    updates.changed()
    return now


@router.delete("/{category_id}")
def delete(category_id: str):
    with common.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row(db, category_id)
        categories.release(db, category_id)  # its chats are sorted again
        db.execute("DELETE FROM categories WHERE id=?", (category_id,))
        categories.look_again(db)  # and the others penrose filed, for what the list is now
    updates.changed()
    return {"deleted": True}
