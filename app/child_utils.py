from __future__ import annotations
import base64
import io
import re
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Optional
from PIL import Image, ImageOps
from .weeks import ist_today

STANDARDS = [
    "Jr KG",
    "Sr KG",
    "1st Standard",
    "2nd Standard",
    "3rd Standard",
    "4th Standard",
    "5th Standard",
    "6th Standard",
    "7th Standard",
    "8th Standard",
    "9th Standard",
    "10th Standard",
    "11th Standard",
    "12th Standard",
    "College / Graduate",
]

POSITIONS = ["Student", "Monitor"]
_G_CODE_RE = re.compile(r"^G\s*-\s*(\d+)$", re.IGNORECASE)


def generate_next_child_code(db) -> str:
    """Return the next sequential Child ID starting from G-0001 (G-0001, G-0002, ...)."""
    from .models import Child

    rows = db.query(Child.child_code).all()
    existing_codes = {(r[0] or "").strip().upper() for r in rows if r[0]}
    max_num = 0
    for code in existing_codes:
        m = _G_CODE_RE.match(code)
        if m:
            try:
                num = int(m.group(1))
                if num > max_num:
                    max_num = num
            except ValueError:
                pass
    next_num = max_num + 1
    while True:
        candidate = f"G-{next_num:04d}"
        if candidate.upper() not in existing_codes:
            return candidate
        next_num += 1


def parse_dob_strict(dob_str: Optional[str]) -> tuple[Optional[date], Optional[str], Optional[int]]:
    """Parse strictly DD/MM/YYYY format and return (date_obj, formatted_str, calculated_age)."""
    if not dob_str:
        return None, "", None
    cleaned = dob_str.strip().replace("-", "/")
    try:
        dt = datetime.strptime(cleaned, "%d/%m/%Y").date()
        today = ist_today()
        if dt > today:
            return None, "", None
        age = today.year - dt.year - ((today.month, today.day) < (dt.month, dt.day))
        return dt, cleaned, max(0, age)
    except Exception:
        return None, "", None


def promote_standard(current: Optional[str]) -> str:
    """Promote standard to the next academic level (e.g. 1st -> 2nd, 12th -> College)."""
    if not current:
        return ""
    cur = current.strip()

    # Exact match in list
    for idx, s in enumerate(STANDARDS[:-1]):
        if cur.lower() == s.lower():
            return STANDARDS[idx + 1]

    # Cleaned variations (e.g. "1st", "4th", "10")
    cur_no_std = cur.lower().replace("standard", "").replace("std", "").strip()
    for idx, s in enumerate(STANDARDS[:-1]):
        s_no_std = s.lower().replace("standard", "").strip()
        if cur_no_std == s_no_std:
            return STANDARDS[idx + 1]

    # Numeric standards
    if cur_no_std.isdigit():
        val = int(cur_no_std)
        if val < 12:
            next_val = val + 1
            suffix = "th" if 11 <= next_val <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(next_val % 10, "th")
            return f"{next_val}{suffix} Standard"
        return "College / Graduate"

    return cur


NAME_REGEX = re.compile(r"^[A-Za-z\s.'-]+$")


def validate_child_form_data(
    first_name: str,
    father_name: str,
    surname: str,
    dob_str: str,
    gender: str,
    standard: str,
    mobile_number: str,
    child_code: str,
    bal_mandal_id: Optional[int],
    uses_bus: bool = False,
    bus_route: str = "",
    position: str = "Student",
) -> tuple[bool, str]:
    """Validate all child enrollment/edit fields on server-side. Returns (is_valid, error_msg)."""
    # 1. First Name
    fn = (first_name or "").strip()
    if not fn:
        return False, "First Name is required."
    if len(fn) < 2 or len(fn) > 50:
        return False, "First Name must be between 2 and 50 characters."
    if not NAME_REGEX.match(fn):
        return False, "First Name must contain letters and spaces only."

    # 2. Father's Name
    fath = (father_name or "").strip()
    if not fath:
        return False, "Father's Name is required."
    if len(fath) < 2 or len(fath) > 50:
        return False, "Father's Name must be between 2 and 50 characters."
    if not NAME_REGEX.match(fath):
        return False, "Father's Name must contain letters and spaces only."

    # 3. Surname
    sn = (surname or "").strip()
    if not sn:
        return False, "Surname is required."
    if len(sn) < 2 or len(sn) > 50:
        return False, "Surname must be between 2 and 50 characters."
    if not NAME_REGEX.match(sn):
        return False, "Surname must contain letters and spaces only."

    # 4. Date of Birth
    dob_raw = (dob_str or "").strip()
    if not dob_raw:
        return False, "Date of Birth is compulsory and must be entered strictly in DD/MM/YYYY format."
    dt, clean_dob, age = parse_dob_strict(dob_raw)
    if not dt or not clean_dob:
        return False, "Invalid Date of Birth. Must be in strict DD/MM/YYYY format (e.g. 15/05/2015) and cannot be in the future."
    if age is None or age < 3 or age > 25:
        return False, f"Calculated age ({age} yrs) is outside the permissible range. Child age must be between 3 and 25 years."

    # 5. Gender
    gen = (gender or "").strip()
    if gen not in ("Male", "Female"):
        return False, "Please select a valid Gender (Male or Female)."

    # 6. Standard / Grade
    std = (standard or "").strip()
    if not std or std not in STANDARDS:
        return False, "Please select a valid Annual Grade / Standard from the options."

    # 6b. Position (Student or Monitor)
    pos = (position or "Student").strip()
    if pos not in POSITIONS:
        return False, "Position must be either 'Student' or 'Monitor'."

    # 7. Mobile Number
    mob = re.sub(r"[^0-9]", "", mobile_number or "")
    if not mob:
        return False, "Mobile Number is compulsory."
    if len(mob) < 10 or len(mob) > 15:
        return False, "Mobile Number must be a valid phone number (10 to 15 digits)."

    # 8. Child Code
    code = (child_code or "").strip()
    if not code:
        return False, "Child Code / ID is required."
    if len(code) < 3 or len(code) > 40:
        return False, "Child Code must be between 3 and 40 characters."

    # 9. Bal Mandal
    if not bal_mandal_id or int(bal_mandal_id) <= 0:
        return False, "Please select a valid Bal Mandal."

    # 10. Bus transportation
    if uses_bus and bus_route:
        if len(bus_route.strip()) > 100:
            return False, "Bus Route / Stop name cannot exceed 100 characters."

    return True, ""


UPLOAD_DIR = Path(__file__).resolve().parent / "static" / "uploads"
try:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass


def save_normalized_face_photo(data_url: str, prefix: str = "scan") -> str | None:
    """
    Safely saves and normalizes a face photo data URL.
    - Decodes base64 payload.
    - Applies EXIF orientation (crucial for mobile/tablet photos taken in portrait).
    - Converts RGBA/P to RGB.
    - Resizes to max 640px while maintaining aspect ratio (ensures instant face-api detection).
    - Saves as optimized JPEG.
    """
    if not data_url or "," not in data_url:
        return None
    try:
        header, b64 = data_url.split(",", 1)
        b64_clean = b64.strip()
        missing_padding = len(b64_clean) % 4
        if missing_padding:
            b64_clean += "=" * (4 - missing_padding)
        data = base64.b64decode(b64_clean)
        if not data:
            return None

        # Load with PIL and normalize orientation
        with Image.open(io.BytesIO(data)) as pil_img:
            pil_img = ImageOps.exif_transpose(pil_img)
            if pil_img.mode != "RGB":
                pil_img = pil_img.convert("RGB")

            # Scale so longest edge is max 640px
            max_dim = 640
            w, h = pil_img.size
            if max(w, h) > max_dim:
                if w > h:
                    new_w = max_dim
                    new_h = int(h * (max_dim / w))
                else:
                    new_h = max_dim
                    new_w = int(w * (max_dim / h))
                pil_img = pil_img.resize((new_w, new_h), Image.Resampling.LANCZOS)

            name = f"{prefix}_{uuid.uuid4().hex[:12]}.jpg"
            out_path = UPLOAD_DIR / name
            buf = io.BytesIO()
            pil_img.save(buf, format="JPEG", quality=90, optimize=True)
            raw_bytes = buf.getvalue()
            try:
                out_path.write_bytes(raw_bytes)
            except OSError:
                pass

            # Persist to database so photos survive cloud container redeployments
            try:
                from .database import SessionLocal
                from .models import StoredPhoto
                with SessionLocal() as db_session:
                    b64_str = base64.b64encode(raw_bytes).decode("ascii")
                    sp = StoredPhoto(filename=name, data_b64=b64_str)
                    db_session.merge(sp)
                    db_session.commit()
            except Exception as db_err:
                print(f"StoredPhoto DB persistence warning: {db_err}")

            return name
    except Exception as e:
        print(f"Error saving normalized face photo: {e}")
        return None


def _parse_optional_int(val: Optional[str]) -> Optional[int]:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        return None


def apply_child_filters(
    query,
    db,
    *,
    q: Optional[str] = None,
    gender: Optional[str] = None,
    standard: Optional[str] = None,
    position: Optional[str] = None,
    mobile: Optional[str] = None,
    age_min: Optional[str] = None,
    age_max: Optional[str] = None,
    face_status: Optional[str] = None,
    uses_bus: Optional[str] = None,
    zone: Optional[str] = None,
    city: Optional[str] = None,
    leader: Optional[str] = None,
    address: Optional[str] = None,
    guardian: Optional[str] = None,
):
    """Apply comprehensive all-field filters onto a SQLAlchemy Child query."""
    from sqlalchemy import or_
    from .models import Branch, Child, User

    if q and q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(
            or_(
                Child.name.ilike(term),
                Child.child_code.ilike(term),
                Child.mobile_number.ilike(term),
                Child.guardian_name.ilike(term),
                Child.address.ilike(term),
                Child.zone.ilike(term),
                Child.leader_name.ilike(term),
            )
        )

    if gender and gender.strip():
        query = query.filter(Child.gender == gender.strip())

    if standard and standard.strip():
        query = query.filter(Child.standard == standard.strip())

    if position and position.strip():
        query = query.filter(Child.position == position.strip())

    if mobile and mobile.strip():
        query = query.filter(Child.mobile_number.ilike(f"%{mobile.strip()}%"))

    min_age = _parse_optional_int(age_min)
    max_age = _parse_optional_int(age_max)
    if min_age is not None:
        query = query.filter(Child.age >= min_age)
    if max_age is not None:
        query = query.filter(Child.age <= max_age)

    if face_status == "enrolled":
        query = query.filter(Child.face_photo.isnot(None), Child.face_photo != "")
    elif face_status == "pending":
        query = query.filter(or_(Child.face_photo.is_(None), Child.face_photo == ""))

    if uses_bus and uses_bus.strip():
        bus_val = uses_bus.strip()
        if bus_val == "yes":
            query = query.filter(Child.uses_bus.is_(True))
        elif bus_val == "no":
            query = query.filter(Child.uses_bus.is_(False))
        elif bus_val.startswith("route:"):
            route_name = bus_val[6:].strip()
            if route_name:
                query = query.filter(Child.uses_bus.is_(True), Child.bus_route == route_name)

    if zone and zone.strip():
        query = query.filter(Child.zone == zone.strip())

    if city and city.strip():
        query = query.filter(Branch.city == city.strip())

    if leader and leader.strip():
        leader_val = leader.strip()
        sanchalak_mandal_ids = [
            row[0]
            for row in db.query(User.bal_mandal_id)
            .filter(
                User.role == "sanchalak",
                User.full_name == leader_val,
                User.bal_mandal_id.isnot(None),
            )
            .all()
        ]
        if sanchalak_mandal_ids:
            query = query.filter(
                or_(
                    Child.leader_name == leader_val,
                    Child.bal_mandal_id.in_(sanchalak_mandal_ids),
                )
            )
        else:
            query = query.filter(Child.leader_name == leader_val)

    if address and address.strip():
        query = query.filter(Child.address.ilike(f"%{address.strip()}%"))

    if guardian and guardian.strip():
        query = query.filter(Child.guardian_name.ilike(f"%{guardian.strip()}%"))

    return query


def build_child_filter_options(db, mandal_ids: Optional[list[int]] = None, branch_id: Optional[int] = None) -> dict:
    """Collect distinct dropdown options for Child directory filters."""
    from .models import Branch, BusRoute, Child, User

    child_q = db.query(Child)
    if mandal_ids is not None:
        if mandal_ids:
            child_q = child_q.filter(Child.bal_mandal_id.in_(mandal_ids))
        else:
            child_q = child_q.filter(False)

    all_children = child_q.all()
    db_standards = {c.standard.strip() for c in all_children if c.standard and c.standard.strip()}
    standards = list(STANDARDS) + sorted(s for s in db_standards if s not in STANDARDS)

    db_positions = {c.position.strip() for c in all_children if c.position and c.position.strip()}
    positions = list(POSITIONS) + sorted(p for p in db_positions if p not in POSITIONS)

    zones = sorted({c.zone.strip() for c in all_children if c.zone and c.zone.strip()})

    bus_routes_set = {c.bus_route.strip() for c in all_children if c.bus_route and c.bus_route.strip()}
    br_q = db.query(BusRoute).filter(BusRoute.is_active.is_(True))
    if branch_id:
        br_q = br_q.filter(BusRoute.branch_id == branch_id)
    for br in br_q.all():
        if br.name and br.name.strip():
            bus_routes_set.add(br.name.strip())
    bus_routes = sorted(bus_routes_set)

    leaders_set = {c.leader_name.strip() for c in all_children if c.leader_name and c.leader_name.strip()}
    user_q = db.query(User).filter(User.role.in_(["sanchalak", "branch_admin"]), User.is_active.is_(True))
    if branch_id:
        user_q = user_q.filter(User.branch_id == branch_id)
    for u in user_q.all():
        if u.full_name and u.full_name.strip():
            leaders_set.add(u.full_name.strip())
    leaders = sorted(leaders_set)
    cities = sorted({
        row[0].strip()
        for row in db.query(Branch.city).distinct().all()
        if row[0] and row[0].strip()
    })

    return {
        "standards": standards,
        "positions": positions,
        "zones": zones,
        "cities": cities,
        "bus_routes": bus_routes,
        "leaders": leaders,
    }

