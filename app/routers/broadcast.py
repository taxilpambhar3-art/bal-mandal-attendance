from __future__ import annotations

import urllib.parse
from typing import Optional

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import and_, desc, or_
from sqlalchemy.orm import Session, joinedload

from ..database import get_db
from ..deps import role_required, safe_int
from ..models import (
    AppSetting,
    Attendance,
    BalMandal,
    Branch,
    BroadcastLog,
    BusRoute,
    Child,
    CourseMaterial,
    Event,
    User,
    WhatsAppGroup,
)
from ..report_utils import visible_events_filter
from ..weeks import current_week_info, ist_now, ist_today

router = APIRouter(tags=["broadcast"])
templates: Jinja2Templates | None = None

_SETTING_DEFAULTS = {
    "broadcast_allow_branch_admin": "1",
    "broadcast_allow_sanchalak": "1",
    "broadcast_templates_only_sanchalak": "0",
    "whatsapp_cloud_phone_id": "",
    "whatsapp_cloud_template": "bal_mandal_notice",
}


def _get_broadcast_settings(db: Session) -> dict[str, str]:
    rows = db.query(AppSetting).filter(AppSetting.key.in_(list(_SETTING_DEFAULTS.keys()))).all()
    vals = dict(_SETTING_DEFAULTS)
    for r in rows:
        vals[r.key] = (r.value or "").strip()
    return vals


def _set_setting(db: Session, key: str, value: str) -> None:
    row = db.get(AppSetting, key)
    if row:
        row.value = value[:255]
        row.updated_at = ist_now()
    else:
        db.add(AppSetting(key=key, value=value[:255]))


def _user_branch_id(user: User) -> Optional[int]:
    if user.role == "branch_admin":
        return user.branch_id
    if user.role == "sanchalak":
        if user.bal_mandal and user.bal_mandal.branch_id:
            return user.bal_mandal.branch_id
        return user.branch_id
    return None


def _role_base(role: str) -> str:
    return {
        "super_admin": "/super-admin",
        "branch_admin": "/branch-admin",
        "sanchalak": "/sanchalak",
    }.get(role, "/sanchalak")


def _can_user_broadcast(user: User, settings: dict[str, str]) -> bool:
    if user.role == "super_admin":
        return True
    if user.role == "branch_admin":
        return settings.get("broadcast_allow_branch_admin", "1") == "1"
    if user.role == "sanchalak":
        return settings.get("broadcast_allow_sanchalak", "1") == "1"
    return False


def _format_wa_phone(raw_phone: str | None) -> str:
    digits = "".join(ch for ch in (raw_phone or "") if ch.isdigit())
    if not digits:
        return ""
    if len(digits) == 10:
        return "91" + digits
    if len(digits) == 11 and digits.startswith("0"):
        return "91" + digits[1:]
    return digits


def _scoped_mandals(db: Session, user: User) -> list[BalMandal]:
    q = db.query(BalMandal).options(joinedload(BalMandal.branch)).filter(BalMandal.is_active.is_(True))
    if user.role == "branch_admin":
        q = q.filter(BalMandal.branch_id == user.branch_id)
    elif user.role == "sanchalak":
        q = q.filter(BalMandal.id == user.bal_mandal_id) if user.bal_mandal_id else q.filter(BalMandal.id == -1)
    return q.order_by(BalMandal.name).all()


def _scoped_groups(db: Session, user: User) -> list[WhatsAppGroup]:
    q = (
        db.query(WhatsAppGroup)
        .options(joinedload(WhatsAppGroup.branch), joinedload(WhatsAppGroup.bal_mandal))
        .filter(WhatsAppGroup.is_active.is_(True))
    )
    if user.role == "branch_admin":
        q = q.filter(or_(WhatsAppGroup.branch_id.is_(None), WhatsAppGroup.branch_id == user.branch_id))
    elif user.role == "sanchalak":
        b_id = _user_branch_id(user)
        m_id = user.bal_mandal_id
        clauses = [WhatsAppGroup.branch_id.is_(None)]
        if b_id is not None:
            clauses.append(and_(WhatsAppGroup.branch_id == b_id, WhatsAppGroup.bal_mandal_id.is_(None)))
        if m_id is not None:
            clauses.append(WhatsAppGroup.bal_mandal_id == m_id)
        q = q.filter(or_(*clauses))
    return q.order_by(WhatsAppGroup.created_at.desc(), WhatsAppGroup.id.desc()).all()


def _render_broadcast_page(request: Request, user: User, db: Session):
    settings = _get_broadcast_settings(db)
    role_base = _role_base(user.role)
    can_broadcast = _can_user_broadcast(user, settings)
    templates_only = (
        user.role == "sanchalak" and settings.get("broadcast_templates_only_sanchalak", "0") == "1"
    )

    mandals = _scoped_mandals(db, user)
    mandal_ids = [m.id for m in mandals]
    branch_id = _user_branch_id(user)

    branches = (
        db.query(Branch).filter(Branch.is_active.is_(True)).order_by(Branch.name).all()
        if user.role == "super_admin"
        else ([db.get(Branch, branch_id)] if branch_id and db.get(Branch, branch_id) else [])
    )

    # Scoped Events
    branch_bm_ids = [m.id for m in mandals] if user.role == "branch_admin" else None
    evt_filter = visible_events_filter(user, branch_bm_ids=branch_bm_ids)
    events = (
        db.query(Event)
        .filter(Event.is_active.is_(True), evt_filter)
        .order_by(Event.event_date.desc(), Event.id.desc())
        .limit(25)
        .all()
    )

    # Active Course Materials
    courses = (
        db.query(CourseMaterial)
        .filter(CourseMaterial.is_active.is_(True))
        .order_by(CourseMaterial.created_at.desc(), CourseMaterial.id.desc())
        .limit(25)
        .all()
    )

    # Bus Routes
    bus_q = db.query(BusRoute).options(joinedload(BusRoute.branch)).filter(BusRoute.is_active.is_(True))
    if branch_id is not None:
        bus_q = bus_q.filter(BusRoute.branch_id == branch_id)
    bus_routes = bus_q.order_by(BusRoute.name).all()

    # WhatsApp Groups + parent counts
    groups = _scoped_groups(db, user)
    all_children = (
        db.query(Child)
        .options(joinedload(Child.bal_mandal).joinedload(BalMandal.branch))
        .filter(Child.bal_mandal_id.in_(mandal_ids), Child.is_active.is_(True))
        .order_by(Child.name)
        .all()
        if mandal_ids
        else []
    )
    total_parents = len({c.mobile_number.strip() for c in all_children if c.mobile_number and c.mobile_number.strip()}) or len(all_children)

    # Current week absentees
    info = current_week_info()
    present_ids = set()
    if mandal_ids:
        p_rows = (
            db.query(Attendance.child_id)
            .filter(
                Attendance.bal_mandal_id.in_(mandal_ids),
                Attendance.year == info["year"],
                Attendance.month == info["month"],
                Attendance.week_number == info["week_number"],
                Attendance.status == "present",
            )
            .distinct()
            .all()
        )
        present_ids = {r[0] for r in p_rows}

    absentees = []
    for c in all_children:
        if c.id in present_ids:
            continue
        wa_num = _format_wa_phone(c.mobile_number)
        mandal_name = c.bal_mandal.name if c.bal_mandal else "Bal Mandal"
        branch_name = c.bal_mandal.branch.name if c.bal_mandal and c.bal_mandal.branch else ""
        guardian = (c.guardian_name or "Parent").strip()
        msg_text = (
            f"Jai Swaminarayan {guardian}ji 🙏,\n"
            f"We missed *{c.name}* at *{mandal_name}* Bal Mandal in Week {info['week_number']}. "
            f"Hope everything is well! Looking forward to seeing them in the next Sabha."
        )
        wa_link = f"https://wa.me/{wa_num}?text={urllib.parse.quote(msg_text)}" if wa_num else ""
        absentees.append(
            {
                "child": c,
                "mandal_name": mandal_name,
                "branch_name": branch_name,
                "guardian": guardian,
                "mobile": c.mobile_number or "—",
                "wa_link": wa_link,
                "wa_msg": msg_text,
            }
        )

    # Scoped Broadcast Logs
    logs_q = db.query(BroadcastLog).options(joinedload(BroadcastLog.sender))
    if user.role == "branch_admin":
        logs_q = logs_q.filter(or_(BroadcastLog.branch_id == user.branch_id, BroadcastLog.sent_by_id == user.id))
    elif user.role == "sanchalak":
        logs_q = logs_q.filter(or_(BroadcastLog.bal_mandal_id == user.bal_mandal_id, BroadcastLog.sent_by_id == user.id))
    logs = logs_q.order_by(desc(BroadcastLog.created_at), desc(BroadcastLog.id)).limit(40).all()

    base_url = str(request.base_url).rstrip("/")
    bootstrap_data = {
        "events": [
            {
                "id": e.id,
                "title": e.title,
                "date": e.event_date.strftime("%d %b %Y") if e.event_date else "",
                "time": (f"{e.event_time} - {e.event_end_time}" if (e.event_time and e.event_end_time) else (e.event_time or e.attendance_start_time or "")),
                "venue": e.location or "",
                "notes": (e.description or "").strip(),
            }
            for e in events
        ],
        "courses": [
            {
                "id": c.id,
                "title": c.title,
                "category": c.category,
                "grade": c.target_grade,
                "notes": (c.description or "").strip(),
                "url": c.external_url or f"{base_url}/sanchalak/courses",
            }
            for c in courses
        ],
        "bus_routes": [
            {
                "id": br.id,
                "title": br.name,
                "branch": br.branch.name if br.branch else "",
            }
            for br in bus_routes
        ],
        "groups": [
            {
                "id": g.id,
                "name": g.name,
                "branch": g.branch.name if g.branch else "All Branches",
                "mandal": g.bal_mandal.name if g.bal_mandal else "All Bal Mandals",
                "audience": g.audience,
                "invite_link": g.invite_link,
            }
            for g in groups
        ],
    }

    return templates.TemplateResponse(
        "broadcast/index.html",
        {
            "request": request,
            "user": user,
            "active": "broadcast",
            "week": info,
            "role_base": role_base,
            "is_super_admin": user.role == "super_admin",
            "can_broadcast": can_broadcast,
            "templates_only": templates_only,
            "settings": settings,
            "branches": branches,
            "mandals": mandals,
            "groups": groups,
            "absentees": absentees,
            "total_children": len(all_children),
            "total_parents": total_parents,
            "logs": logs,
            "bootstrap_data": bootstrap_data,
        },
    )


@router.get("/super-admin/broadcast")
def super_admin_broadcast(request: Request, user: User = Depends(role_required("super_admin")), db: Session = Depends(get_db)):
    return _render_broadcast_page(request, user, db)


@router.get("/branch-admin/broadcast")
def branch_admin_broadcast(request: Request, user: User = Depends(role_required("branch_admin")), db: Session = Depends(get_db)):
    return _render_broadcast_page(request, user, db)


@router.get("/sanchalak/broadcast")
def sanchalak_broadcast(request: Request, user: User = Depends(role_required("sanchalak")), db: Session = Depends(get_db)):
    return _render_broadcast_page(request, user, db)


def _handle_group_add(
    user: User,
    db: Session,
    *,
    name: str,
    invite_link: str,
    audience: str,
    branch_id: str,
    mandal_id: str,
) -> str:
    base = _role_base(user.role)
    clean_name = (name or "").strip()[:160]
    if not clean_name:
        return f"{base}/broadcast?tab=groups&error=group_name"

    clean_link = (invite_link or "").strip()
    if clean_link and not (clean_link.startswith("http://") or clean_link.startswith("https://")):
        clean_link = "https://" + clean_link
    clean_link = clean_link[:500]

    b_id: Optional[int] = None
    m_id: Optional[int] = None
    if user.role == "super_admin":
        b_id = safe_int(branch_id)
        m_id = safe_int(mandal_id)
        if m_id and not b_id:
            bm = db.get(BalMandal, m_id)
            b_id = bm.branch_id if bm else None
    elif user.role == "branch_admin":
        b_id = user.branch_id
        cand_m = safe_int(mandal_id)
        if cand_m:
            bm = db.get(BalMandal, cand_m)
            if bm and bm.branch_id == user.branch_id:
                m_id = bm.id
    elif user.role == "sanchalak":
        b_id = _user_branch_id(user)
        m_id = user.bal_mandal_id

    db.add(
        WhatsAppGroup(
            name=clean_name,
            branch_id=b_id,
            bal_mandal_id=m_id,
            audience=(audience or "All Parents").strip()[:80],
            invite_link=clean_link,
            created_by_id=user.id,
        )
    )
    db.commit()
    return f"{base}/broadcast?tab=groups&msg=group_added"


@router.post("/super-admin/broadcast/groups/add")
def sa_group_add(
    request: Request,
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    name: str = Form(""),
    invite_link: str = Form(""),
    audience: str = Form("All Parents"),
    branch_id: str = Form(""),
    mandal_id: str = Form(""),
):
    return RedirectResponse(_handle_group_add(user, db, name=name, invite_link=invite_link, audience=audience, branch_id=branch_id, mandal_id=mandal_id), status_code=303)


@router.post("/branch-admin/broadcast/groups/add")
def ba_group_add(
    request: Request,
    user: User = Depends(role_required("branch_admin")),
    db: Session = Depends(get_db),
    name: str = Form(""),
    invite_link: str = Form(""),
    audience: str = Form("All Parents"),
    mandal_id: str = Form(""),
):
    return RedirectResponse(_handle_group_add(user, db, name=name, invite_link=invite_link, audience=audience, branch_id="", mandal_id=mandal_id), status_code=303)


@router.post("/sanchalak/broadcast/groups/add")
def sc_group_add(
    request: Request,
    user: User = Depends(role_required("sanchalak")),
    db: Session = Depends(get_db),
    name: str = Form(""),
    invite_link: str = Form(""),
    audience: str = Form("All Parents"),
):
    return RedirectResponse(_handle_group_add(user, db, name=name, invite_link=invite_link, audience=audience, branch_id="", mandal_id=""), status_code=303)


def _handle_group_delete(user: User, db: Session, group_id: int) -> str:
    base = _role_base(user.role)
    grp = db.get(WhatsAppGroup, group_id)
    if grp:
        allowed = (
            user.role == "super_admin"
            or (user.role == "branch_admin" and grp.branch_id == user.branch_id)
            or (user.role == "sanchalak" and (grp.bal_mandal_id == user.bal_mandal_id or grp.created_by_id == user.id))
        )
        if allowed:
            db.delete(grp)
            db.commit()
    return f"{base}/broadcast?tab=groups&msg=group_deleted"


@router.post("/super-admin/broadcast/groups/{group_id}/delete")
def sa_group_delete(group_id: int, user: User = Depends(role_required("super_admin")), db: Session = Depends(get_db)):
    return RedirectResponse(_handle_group_delete(user, db, group_id), status_code=303)


@router.post("/branch-admin/broadcast/groups/{group_id}/delete")
def ba_group_delete(group_id: int, user: User = Depends(role_required("branch_admin")), db: Session = Depends(get_db)):
    return RedirectResponse(_handle_group_delete(user, db, group_id), status_code=303)


@router.post("/sanchalak/broadcast/groups/{group_id}/delete")
def sc_group_delete(group_id: int, user: User = Depends(role_required("sanchalak")), db: Session = Depends(get_db)):
    return RedirectResponse(_handle_group_delete(user, db, group_id), status_code=303)


async def _handle_send_log(request: Request, user: User, db: Session) -> JSONResponse:
    settings = _get_broadcast_settings(db)
    if not _can_user_broadcast(user, settings):
        return JSONResponse({"ok": False, "error": "Broadcast sending is disabled by Super Admin."}, status_code=403)

    data = await request.json()
    message = str(data.get("message") or "").strip()
    if not message:
        return JSONResponse({"ok": False, "error": "Message cannot be empty."}, status_code=400)

    title = str(data.get("title") or "WhatsApp Broadcast").strip()[:200]
    template_type = str(data.get("template_type") or "custom").strip()[:40]
    channel = str(data.get("channel") or "whatsapp_group").strip()[:40]
    target_group_id = safe_int(str(data.get("target_group_id") or ""))
    target_label = str(data.get("target_label") or "Parents WhatsApp Group").strip()[:200]

    grp = db.get(WhatsAppGroup, target_group_id) if target_group_id else None
    if grp:
        target_label = grp.name[:200]

    log = BroadcastLog(
        title=title,
        template_type=template_type,
        message=message,
        target_group_id=grp.id if grp else None,
        target_label=target_label,
        branch_id=grp.branch_id if grp and grp.branch_id else _user_branch_id(user),
        bal_mandal_id=grp.bal_mandal_id if grp and grp.bal_mandal_id else user.bal_mandal_id,
        sent_by_id=user.id,
        sent_by_role=user.role,
        channel=channel,
    )
    db.add(log)
    db.commit()
    db.refresh(log)

    wa_url = f"https://api.whatsapp.com/send?text={urllib.parse.quote(message)}"
    return JSONResponse(
        {
            "ok": True,
            "id": log.id,
            "wa_url": wa_url,
            "group_invite": grp.invite_link if grp else "",
        }
    )


@router.post("/super-admin/broadcast/send")
async def sa_send_log(request: Request, user: User = Depends(role_required("super_admin")), db: Session = Depends(get_db)):
    return await _handle_send_log(request, user, db)


@router.post("/branch-admin/broadcast/send")
async def ba_send_log(request: Request, user: User = Depends(role_required("branch_admin")), db: Session = Depends(get_db)):
    return await _handle_send_log(request, user, db)


@router.post("/sanchalak/broadcast/send")
async def sc_send_log(request: Request, user: User = Depends(role_required("sanchalak")), db: Session = Depends(get_db)):
    return await _handle_send_log(request, user, db)


def _handle_log_delete(user: User, db: Session, log_id: int) -> str:
    base = _role_base(user.role)
    log = db.get(BroadcastLog, log_id)
    if log and (user.role == "super_admin" or log.sent_by_id == user.id):
        db.delete(log)
        db.commit()
    return f"{base}/broadcast?tab=history&msg=log_deleted"


@router.post("/super-admin/broadcast/logs/{log_id}/delete")
def sa_log_delete(log_id: int, user: User = Depends(role_required("super_admin")), db: Session = Depends(get_db)):
    return RedirectResponse(_handle_log_delete(user, db, log_id), status_code=303)


@router.post("/branch-admin/broadcast/logs/{log_id}/delete")
def ba_log_delete(log_id: int, user: User = Depends(role_required("branch_admin")), db: Session = Depends(get_db)):
    return RedirectResponse(_handle_log_delete(user, db, log_id), status_code=303)


@router.post("/sanchalak/broadcast/logs/{log_id}/delete")
def sc_log_delete(log_id: int, user: User = Depends(role_required("sanchalak")), db: Session = Depends(get_db)):
    return RedirectResponse(_handle_log_delete(user, db, log_id), status_code=303)


def _export_vcf_response(user: User, db: Session, scope_filter: str = "all", mandal_id: str | None = None) -> Response:
    mandals = _scoped_mandals(db, user)
    mandal_ids = [m.id for m in mandals]
    m_id = safe_int(mandal_id)
    if m_id and m_id in mandal_ids:
        mandal_ids = [m_id]

    children = (
        db.query(Child)
        .options(joinedload(Child.bal_mandal).joinedload(BalMandal.branch))
        .filter(Child.bal_mandal_id.in_(mandal_ids), Child.is_active.is_(True))
        .order_by(Child.name)
        .all()
        if mandal_ids
        else []
    )

    if scope_filter == "absent" and mandal_ids:
        info = current_week_info()
        p_rows = (
            db.query(Attendance.child_id)
            .filter(
                Attendance.bal_mandal_id.in_(mandal_ids),
                Attendance.year == info["year"],
                Attendance.month == info["month"],
                Attendance.week_number == info["week_number"],
                Attendance.status == "present",
            )
            .distinct()
            .all()
        )
        p_set = {r[0] for r in p_rows}
        children = [c for c in children if c.id not in p_set]
    elif scope_filter == "bus":
        children = [c for c in children if c.uses_bus]

    vcards: list[str] = []
    seen_phones: set[str] = set()
    for c in children:
        wa_num = _format_wa_phone(c.mobile_number)
        if not wa_num or wa_num in seen_phones:
            continue
        seen_phones.add(wa_num)
        guardian = (c.guardian_name or "Parent").strip()
        m_name = c.bal_mandal.name if c.bal_mandal else "Bal Mandal"
        b_name = c.bal_mandal.branch.name if c.bal_mandal and c.bal_mandal.branch else ""
        fn = f"{guardian} - {c.name} ({c.child_code})"
        org = f"{b_name} - {m_name}".strip(" -")
        vcards.append(
            "\r\n".join(
                [
                    "BEGIN:VCARD",
                    "VERSION:3.0",
                    f"FN:{fn}",
                    f"ORG:{org}",
                    f"TEL;TYPE=CELL:+{wa_num}",
                    f"NOTE:Bal Mandal: {m_name} | Child: {c.name} ({c.child_code})",
                    "END:VCARD",
                ]
            )
        )

    body = "\r\n".join(vcards) + ("\r\n" if vcards else "")
    return Response(
        content=body,
        media_type="text/vcard; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="bal_mandal_parents_{scope_filter}.vcf"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/super-admin/broadcast/contacts.vcf")
def sa_export_vcf(user: User = Depends(role_required("super_admin")), db: Session = Depends(get_db), filter: str = "all", mandal_id: str | None = None):
    return _export_vcf_response(user, db, filter, mandal_id)


@router.get("/branch-admin/broadcast/contacts.vcf")
def ba_export_vcf(user: User = Depends(role_required("branch_admin")), db: Session = Depends(get_db), filter: str = "all", mandal_id: str | None = None):
    return _export_vcf_response(user, db, filter, mandal_id)


@router.get("/sanchalak/broadcast/contacts.vcf")
def sc_export_vcf(user: User = Depends(role_required("sanchalak")), db: Session = Depends(get_db), filter: str = "all"):
    return _export_vcf_response(user, db, filter, None)


@router.post("/super-admin/broadcast/settings")
def sa_broadcast_settings(
    user: User = Depends(role_required("super_admin")),
    db: Session = Depends(get_db),
    allow_branch_admin: str = Form("0"),
    allow_sanchalak: str = Form("0"),
    templates_only_sanchalak: str = Form("0"),
    whatsapp_cloud_phone_id: str = Form(""),
    whatsapp_cloud_template: str = Form("bal_mandal_notice"),
):
    _set_setting(db, "broadcast_allow_branch_admin", "1" if allow_branch_admin == "1" else "0")
    _set_setting(db, "broadcast_allow_sanchalak", "1" if allow_sanchalak == "1" else "0")
    _set_setting(db, "broadcast_templates_only_sanchalak", "1" if templates_only_sanchalak == "1" else "0")
    _set_setting(db, "whatsapp_cloud_phone_id", (whatsapp_cloud_phone_id or "").strip())
    _set_setting(db, "whatsapp_cloud_template", (whatsapp_cloud_template or "bal_mandal_notice").strip())
    db.commit()
    return RedirectResponse("/super-admin/broadcast?tab=history&msg=settings_saved", status_code=303)
