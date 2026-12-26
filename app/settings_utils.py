from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from sqlalchemy.orm import Session

from .models import AppSetting, Attendance
from .weeks import current_week_info, ist_now

SCAN_COOLDOWN_KEY = "scan_cooldown_minutes"
DEFAULT_SCAN_COOLDOWN_MINUTES = 120  # 2 hours default
MAX_SCAN_COOLDOWN_MINUTES = 10080  # 7 days max (168 hours)

LATEST_ANDROID_VERSION = "1.0.5"
LATEST_ANDROID_VERSION_CODE = 6
LATEST_APK_URL = "https://github.com/taxilpambhar3-art/bal-mandal-attendance/releases/latest/download/BalMandalAttendance.apk"
APP_UPDATE_HIGHLIGHTS = [
    "Mobile status-bar & lock-screen event notifications",
    "Working Print / Save as PDF and Excel CSV Export",
    "Direct in-app update alert with one-tap APK download",
]


def get_scan_cooldown_minutes(db: Session) -> int:
    """Return configured face-scan re-scan cooldown duration in minutes (default: 120 = 2 hours)."""
    setting = db.get(AppSetting, SCAN_COOLDOWN_KEY)
    if setting and setting.value is not None:
        try:
            val = int(str(setting.value).strip())
            return max(0, min(MAX_SCAN_COOLDOWN_MINUTES, val))
        except (ValueError, TypeError):
            pass
    return DEFAULT_SCAN_COOLDOWN_MINUTES


def set_scan_cooldown_minutes(db: Session, minutes: int) -> int:
    """Persist the Super-Admin-configured face-scan cooldown timer in minutes."""
    clamped = max(0, min(MAX_SCAN_COOLDOWN_MINUTES, int(minutes)))
    setting = db.get(AppSetting, SCAN_COOLDOWN_KEY)
    now = ist_now()
    if setting:
        setting.value = str(clamped)
        setting.updated_at = now
    else:
        db.add(AppSetting(key=SCAN_COOLDOWN_KEY, value=str(clamped), updated_at=now))
    db.commit()
    return clamped


def format_cooldown_label(minutes: int) -> str:
    """Return human-readable label like '2 Hours', '1h 30m', '30 Mins', or 'Disabled (Off)'."""
    m = max(0, int(minutes))
    if m == 0:
        return "Disabled (Off)"
    hrs, rem = divmod(m, 60)
    if hrs and rem:
        return f"{hrs}h {rem}m"
    if hrs:
        return "1 Hour" if hrs == 1 else f"{hrs} Hours"
    return "1 Min" if rem == 1 else f"{rem} Mins"


def format_cooldown_short(minutes: int) -> str:
    """Return compact label like '2h', '1h 30m', '30m', or 'Off'."""
    m = max(0, int(minutes))
    if m == 0:
        return "Off"
    hrs, rem = divmod(m, 60)
    if hrs and rem:
        return f"{hrs}h {rem}m"
    if hrs:
        return f"{hrs}h"
    return f"{rem}m"


def check_child_scan_cooldown(db: Session, child_id: int, child_name: str = "") -> dict | None:
    """
    Check if the child has a verified present scan within the configured cooldown timer.
    Returns cooldown details dict if active, or None if scanning is allowed (or disabled).
    """
    cooldown_mins = get_scan_cooldown_minutes(db)
    if cooldown_mins <= 0:
        return None

    now = ist_now()
    cooldown_limit = now - timedelta(minutes=cooldown_mins)
    recent_att = (
        db.query(Attendance)
        .filter(
            Attendance.child_id == child_id,
            Attendance.status == "present",
            Attendance.scanned_at >= cooldown_limit,
        )
        .order_by(Attendance.scanned_at.desc())
        .first()
    )
    if not recent_att:
        return None

    next_allowed = recent_att.scanned_at + timedelta(minutes=cooldown_mins)
    remaining = max(timedelta(0), next_allowed - now)
    total_secs = int(remaining.total_seconds())
    hours_left = total_secs // 3600
    mins_left = (total_secs % 3600) // 60
    secs_left = total_secs % 60
    if hours_left > 0:
        remaining_str = f"{hours_left}h {mins_left}m"
    elif mins_left > 0:
        remaining_str = f"{mins_left}m"
    else:
        remaining_str = f"{secs_left}s"

    next_time_str = next_allowed.strftime("%I:%M %p")
    scanned_time_str = recent_att.scanned_at.strftime("%I:%M %p")
    label = format_cooldown_label(cooldown_mins)
    short_label = format_cooldown_short(cooldown_mins)
    prefix = f"{child_name} is already marked present!" if child_name else "Child is already marked present!"
    message = (
        f"{prefix} {label} scan cooldown active. "
        f"Next scan allowed in {remaining_str} (at {next_time_str})."
    )
    return {
        "recent_att": recent_att,
        "cooldown_minutes": cooldown_mins,
        "cooldown_label": label,
        "cooldown_short": short_label,
        "last_scanned_at": scanned_time_str,
        "next_scan_time": next_time_str,
        "remaining_time": remaining_str,
        "message": message,
    }


def record_manual_attendance(
    db: Session,
    marked_by_user_id: int,
    child_id: int,
    bal_mandal_id: int,
    child_name: str = "",
    live_photo: str | None = None,
) -> tuple[str, Attendance | None, dict | None]:
    """Record a quick manual attendance entry unless cooldown or today's regular attendance exists."""
    cooldown_info = check_child_scan_cooldown(db, child_id, child_name)
    if cooldown_info:
        return "cooldown", cooldown_info["recent_att"], cooldown_info

    week = current_week_info()
    existing = (
        db.query(Attendance)
        .filter(
            Attendance.child_id == child_id,
            Attendance.attendance_date == week["date"],
            Attendance.event_id.is_(None),
        )
        .first()
    )
    if existing:
        return "already_marked", existing, None

    att = Attendance(
        child_id=child_id,
        bal_mandal_id=bal_mandal_id,
        attendance_date=week["date"],
        year=week["year"],
        month=week["month"],
        week_number=week["week_number"],
        scanned_at=ist_now(),
        scan_photo=live_photo or None,
        status="present",
        marked_by=marked_by_user_id,
    )
    db.add(att)
    db.commit()
    return "marked", att, None


def build_manual_attendance_redirect(
    next_url: str,
    prefix: str,
    status: str,
    child_name: str,
    cooldown_info: dict | None = None,
) -> str | None:
    """Return safe relative redirect URL with inline status query params, or None if invalid/unset."""
    target = (next_url or "").strip()
    if not target.startswith(prefix) or target.startswith("//"):
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    drop_keys = {"marked", "already_marked", "cooldown", "remaining", "child_name"}
    kept = [(k, v) for k, v in parse_qsl(parts.query) if k not in drop_keys]
    kept.append(("child_name", child_name))
    if status == "cooldown" and cooldown_info:
        kept.append(("cooldown", "1"))
        kept.append(("remaining", cooldown_info.get("remaining_time", "")))
    elif status == "already_marked":
        kept.append(("already_marked", "1"))
    else:
        kept.append(("marked", "1"))
    return urlunsplit(("", "", parts.path, urlencode(kept), ""))
