from __future__ import annotations
import base64
import gzip
import io
import mimetypes
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from ..database import UPLOAD_DIR, get_db
from ..deps import login_required, role_required
from ..models import AppNotification, CourseFile, CourseMaterial, User
from ..weeks import current_week_info
from .notifications import create_course_notification

router = APIRouter(tags=["courses"])
templates: Jinja2Templates | None = None

COURSE_CATEGORIES = [
    "Bal Sabha Syllabus",
    "Mukhpath / Shlokas",
    "Katha / Stories",
    "Vachanamrut / Satsang",
    "Activities & Games",
    "Exam / Quiz",
    "Sanchalak Guide",
    "General",
]

COURSE_GRADES = [
    "All Grades",
    "Jr KG – 4th Standard",
    "5th – 8th Standard",
    "9th – 12th Standard",
    "College / Graduate",
    "Sanchalaks / Coordinators",
]

MATERIAL_TYPES = [
    ("pdf", "PDF Document"),
    ("document", "Document / File"),
    ("video", "Video / Session"),
    ("audio", "Audio / Katha"),
    ("image", "Image / Poster"),
    ("link", "External Link"),
    ("notes", "Reading Notes"),
]

_EXT_MIME_FALLBACK = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}


def _resolve_mime_type(filename: str, content_type: Optional[str]) -> str:
    ext = Path(filename or "").suffix.lower()
    clean_ct = (content_type or "").strip()
    if clean_ct and clean_ct != "application/octet-stream":
        return clean_ct[:120]
    guessed = mimetypes.guess_type(filename or "")[0]
    if guessed:
        return guessed[:120]
    return _EXT_MIME_FALLBACK.get(ext, "application/octet-stream")[:120]

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB raw input (auto-compressed on save)


def _format_file_size(size_bytes: Optional[int]) -> str:
    if not size_bytes or size_bytes <= 0:
        return ""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{round(size_bytes / 1024, 1)} KB"
    return f"{round(size_bytes / (1024 * 1024), 1)} MB"


def _infer_material_type(filename: str, content_type: str, fallback: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf" or "pdf" in content_type:
        return "pdf"
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic"} or content_type.startswith("image/"):
        return "image"
    if ext in {".mp4", ".webm", ".mov", ".mkv", ".avi"} or content_type.startswith("video/"):
        return "video"
    if ext in {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".flac"} or content_type.startswith("audio/"):
        return "audio"
    return fallback or "document"


def _auto_compress_bytes(raw: bytes, orig_name: str, ctype: str) -> tuple[bytes, bool]:
    """
    Automatically compress uploaded file bytes of any type:
    - Images: resize >1600px and re-encode with Pillow optimization if smaller.
    - All other files (PDF, DOC, PPT, XLS, TXT, audio, video, etc.): gzip-compress if smaller.
    Returns (stored_bytes, is_compressed).
    """
    ext = Path(orig_name).suffix.lower()
    is_image = ext in {".jpg", ".jpeg", ".png", ".webp"} or ctype in {"image/jpeg", "image/png", "image/webp"}

    if is_image:
        try:
            with Image.open(io.BytesIO(raw)) as img:
                img = ImageOps.exif_transpose(img)
                max_dim = 1600
                w, h = img.size
                if max(w, h) > max_dim:
                    scale = max_dim / float(max(w, h))
                    img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
                out = io.BytesIO()
                if ext == ".png":
                    img.save(out, format="PNG", optimize=True)
                elif ext == ".webp":
                    img.save(out, format="WEBP", quality=82, method=6)
                else:
                    if img.mode != "RGB":
                        img = img.convert("RGB")
                    img.save(out, format="JPEG", quality=82, optimize=True)
                compressed_img = out.getvalue()
                if 0 < len(compressed_img) < len(raw):
                    return compressed_img, True
        except Exception:
            pass

    try:
        gz = gzip.compress(raw, compresslevel=6)
        if 0 < len(gz) < len(raw):
            return gz, True
    except Exception:
        pass

    return raw, False


def _save_course_upload(db: Session, upload: UploadFile) -> tuple[str, str, int, int, bool, str] | None:
    if not upload or not upload.filename:
        return None
    try:
        upload.file.seek(0)
    except Exception:
        pass
    raw = upload.file.read(MAX_UPLOAD_BYTES + 1)
    if not raw:
        return None
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("File exceeds maximum allowed size of 50 MB.")

    orig_name = Path(upload.filename).name
    ext = Path(orig_name).suffix.lower()[:12]
    if len(orig_name) > 255:
        stem = Path(orig_name).stem[: max(1, 255 - len(ext))]
        orig_name = f"{stem}{ext}"
    safe_name = f"course_{uuid.uuid4().hex[:14]}{ext}"
    ctype = _resolve_mime_type(orig_name, upload.content_type)

    original_size = len(raw)
    stored_bytes, is_compressed = _auto_compress_bytes(raw, orig_name, ctype)
    compressed_size = len(stored_bytes)

    try:
        (UPLOAD_DIR / safe_name).write_bytes(stored_bytes)
    except OSError:
        pass

    b64_str = base64.b64encode(stored_bytes).decode("ascii")
    db.merge(
        CourseFile(
            filename=safe_name,
            content_type=ctype,
            is_compressed=is_compressed,
            data_b64=b64_str,
        )
    )
    return safe_name, orig_name, original_size, compressed_size, is_compressed, ctype


def _delete_course_file(db: Session, file_name: Optional[str]) -> None:
    if not file_name:
        return
    safe_name = Path(file_name).name
    cf = db.get(CourseFile, safe_name)
    if cf:
        db.delete(cf)
    disk_path = UPLOAD_DIR / safe_name
    if disk_path.exists() and disk_path.is_file():
        try:
            disk_path.unlink()
        except OSError:
            pass


def _render_courses_directory(
    request: Request,
    user: User,
    db: Session,
    *,
    q: Optional[str] = None,
    category: Optional[str] = None,
    target_grade: Optional[str] = None,
    material_type: Optional[str] = None,
):
    query = (
        db.query(CourseMaterial)
        .options(joinedload(CourseMaterial.creator))
        .filter(CourseMaterial.is_active.is_(True))
    )

    search_q = (q or "").strip()
    if search_q:
        term = f"%{search_q}%"
        query = query.filter(
            or_(
                CourseMaterial.title.ilike(term),
                CourseMaterial.description.ilike(term),
                CourseMaterial.original_filename.ilike(term),
                CourseMaterial.category.ilike(term),
            )
        )
    if category and category.strip():
        query = query.filter(CourseMaterial.category == category.strip())
    if target_grade and target_grade.strip():
        query = query.filter(CourseMaterial.target_grade == target_grade.strip())
    if material_type and material_type.strip():
        query = query.filter(CourseMaterial.material_type == material_type.strip())

    materials = query.order_by(CourseMaterial.created_at.desc(), CourseMaterial.id.desc()).all()
    total_materials = db.query(CourseMaterial).filter(CourseMaterial.is_active.is_(True)).count()

    role_base = {
        "super_admin": "/super-admin",
        "branch_admin": "/branch-admin",
        "sanchalak": "/sanchalak",
    }.get(user.role, "/sanchalak")

    return templates.TemplateResponse(
        "courses/directory.html",
        {
            "request": request,
            "user": user,
            "active": "courses",
            "week": current_week_info(),
            "materials": materials,
            "total_materials": total_materials,
            "is_super_admin": user.role == "super_admin",
            "role_base": role_base,
            "categories": COURSE_CATEGORIES,
            "grades": COURSE_GRADES,
            "material_types": MATERIAL_TYPES,
            "format_file_size": _format_file_size,
            "filters": {
                "q": search_q,
                "category": (category or "").strip(),
                "target_grade": (target_grade or "").strip(),
                "material_type": (material_type or "").strip(),
            },
        },
    )


@router.get("/super-admin/courses")
def super_admin_courses(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    q: str | None = None,
    category: str | None = None,
    target_grade: str | None = None,
    material_type: str | None = None,
):
    return _render_courses_directory(
        request, user, db, q=q, category=category, target_grade=target_grade, material_type=material_type
    )


@router.get("/branch-admin/courses")
def branch_admin_courses(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    q: str | None = None,
    category: str | None = None,
    target_grade: str | None = None,
    material_type: str | None = None,
):
    return _render_courses_directory(
        request, user, db, q=q, category=category, target_grade=target_grade, material_type=material_type
    )


@router.get("/sanchalak/courses")
def sanchalak_courses(
    request: Request,
    user: User = Depends(role_required("sanchalak")),
    db: Session = Depends(get_db),
    q: str | None = None,
    category: str | None = None,
    target_grade: str | None = None,
    material_type: str | None = None,
):
    return _render_courses_directory(
        request, user, db, q=q, category=category, target_grade=target_grade, material_type=material_type
    )


@router.post("/super-admin/courses/add")
def super_admin_course_add(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    title: str = Form(""),
    category: str = Form("General"),
    target_grade: str = Form("All Grades"),
    material_type: str = Form(""),
    description: str = Form(""),
    external_url: str = Form(""),
    material_file: UploadFile | None = File(None),
):
    clean_title = (title or "").strip()[:200]
    if not clean_title and material_file and material_file.filename:
        clean_title = Path(material_file.filename).stem.strip()[:200]
    if not clean_title:
        return RedirectResponse("/super-admin/courses?error=title_required", status_code=303)

    clean_url = (external_url or "").strip()
    if clean_url and not (clean_url.startswith("http://") or clean_url.startswith("https://")):
        clean_url = "https://" + clean_url
    clean_url = clean_url[:500]

    file_name = None
    orig_name = None
    original_size = None
    file_size = None
    is_compressed = False
    final_type = (material_type or "document").strip()[:30]

    if material_file and material_file.filename:
        try:
            saved = _save_course_upload(db, material_file)
            if saved:
                file_name, orig_name, original_size, file_size, is_compressed, ctype = saved
                final_type = _infer_material_type(orig_name, ctype, final_type)
        except ValueError:
            db.rollback()
            return RedirectResponse("/super-admin/courses?error=file_too_large", status_code=303)
        except Exception as exc:
            print("Course upload error:", exc)
            db.rollback()
            return RedirectResponse("/super-admin/courses?error=upload_failed", status_code=303)
    elif clean_url and final_type in {"", "document"}:
        final_type = "link"
    elif not clean_url and (description or "").strip() and final_type in {"", "document"}:
        final_type = "notes"
    elif not final_type:
        final_type = "document"

    item = CourseMaterial(
        title=clean_title,
        category=(category or "General").strip()[:80],
        target_grade=(target_grade or "All Grades").strip()[:60],
        material_type=final_type[:30],
        description=(description or "").strip(),
        file_name=file_name,
        original_filename=orig_name,
        original_size=original_size,
        file_size=file_size,
        is_compressed=is_compressed,
        external_url=clean_url,
        created_by_id=user.id,
    )
    try:
        db.add(item)
        db.commit()
    except Exception as exc:
        print("Course publish DB error:", exc)
        db.rollback()
        return RedirectResponse("/super-admin/courses?error=save_failed", status_code=303)

    try:
        create_course_notification(
            db,
            title=item.title,
            category=item.category,
            target_grade=item.target_grade,
            description=item.description or "",
            original_filename=item.original_filename,
            creator=user,
        )
    except Exception as exc:
        print("Course notification dispatch warning:", exc)
        db.rollback()

    return RedirectResponse("/super-admin/courses?added=1", status_code=303)


@router.post("/super-admin/courses/{material_id}/edit")
def super_admin_course_edit(
    material_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    title: str = Form(""),
    category: str = Form("General"),
    target_grade: str = Form("All Grades"),
    material_type: str = Form(""),
    description: str = Form(""),
    external_url: str = Form(""),
    material_file: UploadFile | None = File(None),
):
    item = db.get(CourseMaterial, material_id)
    if not item:
        return RedirectResponse("/super-admin/courses?error=not_found", status_code=303)

    clean_title = (title or "").strip()[:200]
    if clean_title:
        item.title = clean_title
    item.category = (category or item.category or "General").strip()[:80]
    item.target_grade = (target_grade or item.target_grade or "All Grades").strip()[:60]
    item.description = (description or "").strip()

    clean_url = (external_url or "").strip()
    if clean_url and not (clean_url.startswith("http://") or clean_url.startswith("https://")):
        clean_url = "https://" + clean_url
    item.external_url = clean_url[:500]

    final_type = (material_type or item.material_type or "document").strip()[:30]
    if material_file and material_file.filename:
        try:
            old_file = item.file_name
            saved = _save_course_upload(db, material_file)
            if saved:
                item.file_name, item.original_filename, item.original_size, item.file_size, item.is_compressed, ctype = saved
                final_type = _infer_material_type(item.original_filename, ctype, "document")
                _delete_course_file(db, old_file)
        except ValueError:
            db.rollback()
            return RedirectResponse("/super-admin/courses?error=file_too_large", status_code=303)
        except Exception as exc:
            print("Course edit upload error:", exc)
            db.rollback()
            return RedirectResponse("/super-admin/courses?error=upload_failed", status_code=303)
    elif not item.file_name:
        if clean_url:
            final_type = "link"
        elif item.description:
            final_type = "notes"
    item.material_type = final_type[:30]

    try:
        db.commit()
    except Exception as exc:
        print("Course edit DB error:", exc)
        db.rollback()
        return RedirectResponse("/super-admin/courses?error=save_failed", status_code=303)
    return RedirectResponse("/super-admin/courses?updated=1", status_code=303)


@router.post("/super-admin/courses/{material_id}/delete")
def super_admin_course_delete(
    material_id: int,
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
):
    item = db.get(CourseMaterial, material_id)
    if item:
        db.query(AppNotification).filter(
            AppNotification.notification_type == "course_added",
            AppNotification.title == f"📚 New Course Material: {item.title}"[:200],
        ).update({"is_active": False}, synchronize_session=False)
        _delete_course_file(db, item.file_name)
        db.delete(item)
        db.commit()
    return RedirectResponse("/super-admin/courses?deleted=1", status_code=303)


@router.get("/courses/files/{filename}")
def serve_course_file(
    filename: str,
    download: int = 0,
    user: User = Depends(login_required),
    db: Session = Depends(get_db),
):
    safe_name = Path(filename).name
    cf = db.get(CourseFile, safe_name)
    mat = db.query(CourseMaterial).filter(CourseMaterial.file_name == safe_name).first()
    display_name = (mat.original_filename if mat and mat.original_filename else safe_name).replace('"', "")
    disposition = "attachment" if download else "inline"
    ctype = _resolve_mime_type(display_name, cf.content_type if cf else None)
    headers = {
        "Content-Disposition": f'{disposition}; filename="{display_name}"',
        "Cache-Control": "private, max-age=3600",
    }

    raw: Optional[bytes] = None
    disk_path = UPLOAD_DIR / safe_name
    if disk_path.exists() and disk_path.is_file() and disk_path.stat().st_size > 0:
        raw = disk_path.read_bytes()
    elif cf and cf.data_b64:
        raw = base64.b64decode(cf.data_b64)
        try:
            disk_path.write_bytes(raw)
        except OSError:
            pass

    if raw is None:
        return Response(content="File not found", status_code=404)

    # Transparently decompress gzip-compressed course files before serving
    if raw[:2] == b"\x1f\x8b" and ((cf and cf.is_compressed) or (mat and mat.is_compressed)):
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass

    return Response(content=raw, media_type=ctype, headers=headers)
