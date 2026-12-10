"""The selectable, searchable books exposed to Ask."""

from fastapi import APIRouter, Depends

from ..deps import core, require

router = APIRouter(prefix="/api", tags=["library"])


@router.get("/library/books", dependencies=[Depends(require("read"))])
def books(app=Depends(core)):
    if not (app.paths.library_dir / "library.db").is_file():
        return {"books": []}
    rows = app.library.store.db.query(
        "SELECT id, COALESCE(NULLIF(title, ''), original_name) AS title FROM docs "
        "WHERE status IN ('reading', 'queued', 'done') AND passages > 0 ORDER BY title COLLATE NOCASE, id")
    return {"books": [dict(row) for row in rows]}
