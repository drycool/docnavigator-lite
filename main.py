import os
import re
import sys
import threading
import zipfile
from pathlib import Path
from typing import Iterable

from docx import Document
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func
from sqlmodel import Session, SQLModel, create_engine, delete, select

from models import CodeEntry


CODE_PATTERN = re.compile(r"\b[А-ЯЁ][\s-]*\d{2,6}\b", re.IGNORECASE)
NODE_HEADER_PATTERN = re.compile(r"(node|уз[её]л|номер\s*узла)", re.IGNORECASE)


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_templates_dir(base_dir: Path) -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")) / "templates"
    return base_dir / "templates"


BASE_DIR = get_base_dir()
DOCS_DIR = BASE_DIR / "docs"
TEMPLATES_DIR = get_templates_dir(BASE_DIR)
DB_PATH = BASE_DIR / "index.db"

DOCS_DIR.mkdir(parents=True, exist_ok=True)

engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False})
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
app = FastAPI(title="DocNavigator Lite")


def normalize_code(raw_code: str) -> str:
    compact = raw_code.strip().upper().replace("Ё", "Е")
    compact = re.sub(r"[\s-]+", " ", compact)
    return compact


def normalize_code_key(raw_code: str) -> str:
    return re.sub(r"[\s-]+", "", normalize_code(raw_code))


def extract_codes(value: str) -> list[str]:
    matches = [normalize_code(match.group(0)) for match in CODE_PATTERN.finditer(value or "")]
    return list(dict.fromkeys(matches))


def iter_table_rows(document: Document) -> Iterable[list[str]]:
    for table in document.tables:
        for row in table.rows:
            yield [cell.text.strip() for cell in row.cells]


def looks_like_header_row(row: list[str]) -> bool:
    if not row:
        return False
    joined = " ".join(cell for cell in row if cell).lower()
    return any(keyword in joined for keyword in ("code", "node", "уз", "номер"))


def detect_node_column(header_row: list[str]) -> int | None:
    for index, cell in enumerate(header_row):
        if NODE_HEADER_PATTERN.search(cell or ""):
            return index
    return None


def detect_node_number(row: list[str], codes: list[str], node_column: int | None = None) -> str:
    if node_column is not None and node_column < len(row):
        candidate = row[node_column].strip()
        if candidate and candidate not in codes:
            return candidate

    normalized_codes = set(codes)
    for cell in row:
        if not cell:
            continue
        if normalize_code(cell) not in normalized_codes:
            return cell
    return row[0] if row else ""


def extract_entries_from_docx(file_path: Path) -> list[CodeEntry]:
    document = Document(file_path)
    entries: list[CodeEntry] = []
    seen: set[tuple[str, str]] = set()
    node_column: int | None = None

    for row in iter_table_rows(document):
        row_text = " | ".join(filter(None, row))
        if not row_text:
            continue

        if looks_like_header_row(row):
            detected_column = detect_node_column(row)
            if detected_column is not None:
                node_column = detected_column
            continue

        codes = extract_codes(row_text)
        if not codes:
            continue

        node_number = detect_node_number(row, codes, node_column)
        for code in codes:
            key = (code, node_number)
            if key in seen:
                continue
            seen.add(key)
            entries.append(
                CodeEntry(
                    code=code,
                    filename=file_path.name,
                    node_number=node_number,
                )
            )

    return entries


def iter_docx_files(directory: Path) -> Iterable[Path]:
    for file_path in sorted(directory.glob("*.docx")):
        name = file_path.name
        if name.startswith("~$"):
            continue
        if not file_path.is_file():
            continue
        yield file_path


def rebuild_index() -> int:
    SQLModel.metadata.create_all(engine)
    indexed_entries: list[CodeEntry] = []

    for file_path in iter_docx_files(DOCS_DIR):
        try:
            indexed_entries.extend(extract_entries_from_docx(file_path))
        except (zipfile.BadZipFile, ValueError, OSError) as exc:
            print(f"Skipping invalid document: {file_path.name} ({exc})", file=sys.stderr)

    with Session(engine) as session:
        session.exec(delete(CodeEntry))
        for entry in indexed_entries:
            session.add(entry)
        session.commit()

    return len(indexed_entries)


def search_entries(search_term: str) -> list[CodeEntry]:
    normalized = normalize_code_key(search_term)
    with Session(engine) as session:
        normalized_db_code = func.replace(func.replace(func.replace(CodeEntry.code, " ", ""), "-", ""), "Ё", "Е")
        statement = (
            select(CodeEntry)
            .where(normalized_db_code.contains(normalized))
            .order_by(CodeEntry.code, CodeEntry.filename, CodeEntry.node_number)
        )
        return list(session.exec(statement))


@app.on_event("startup")
def on_startup() -> None:
    SQLModel.metadata.create_all(engine)


@app.get("/")
def index(request: Request, q: str = Query(default="")):
    results = search_entries(q) if q.strip() else []
    docs_count = len(list(iter_docx_files(DOCS_DIR)))
    with Session(engine) as session:
        indexed_count = session.exec(select(func.count()).select_from(CodeEntry)).one()

    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "query": q,
            "results": results,
            "docs_count": docs_count,
            "indexed_count": indexed_count,
            "index_ready": indexed_count > 0,
        },
    )


@app.post("/refresh")
def refresh_index() -> RedirectResponse:
    rebuild_index()
    return RedirectResponse(url="/", status_code=303)


@app.post("/shutdown")
def shutdown_app() -> dict[str, str]:
    def stop_server() -> None:
        os._exit(0)

    threading.Timer(0.5, stop_server).start()
    return {"status": "shutting_down"}


@app.get("/open/{filename}")
def open_document(filename: str) -> dict[str, str]:
    safe_name = Path(filename).name
    file_path = DOCS_DIR / safe_name
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found")

    os.startfile(str(file_path))
    return {"status": "opened", "filename": safe_name}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000, reload=False)
