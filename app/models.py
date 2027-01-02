from __future__ import annotations
from datetime import date, datetime, time
from typing import Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Time,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base
from .weeks import ist_now, ist_today


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    plain_password: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    full_name: Mapped[str] = mapped_column(String(120))
    mobile: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    role: Mapped[str] = mapped_column(String(30))  # super_admin | branch_admin | sanchalak
    branch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("branches.id"), nullable=True)
    bal_mandal_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bal_mandals.id"), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)

    branch = relationship("Branch", back_populates="admins", foreign_keys=[branch_id])
    bal_mandal = relationship("BalMandal", back_populates="sanchalak", foreign_keys=[bal_mandal_id])


class Branch(Base):
    __tablename__ = "branches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    code: Mapped[str] = mapped_column(String(40), unique=True)
    city: Mapped[str] = mapped_column(String(80))
    phone: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)

    admins = relationship("User", back_populates="branch", foreign_keys="User.branch_id")
    bal_mandals = relationship("BalMandal", back_populates="branch")


class BalMandal(Base):
    __tablename__ = "bal_mandals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    weekday: Mapped[str] = mapped_column(String(20))  # Gujarati day name
    meeting_time: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)

    branch = relationship("Branch", back_populates="bal_mandals")
    sanchalak = relationship("User", back_populates="bal_mandal", foreign_keys="User.bal_mandal_id", uselist=False)
    children = relationship("Child", back_populates="bal_mandal")
    attendances = relationship("Attendance", back_populates="bal_mandal")


class Child(Base):
    __tablename__ = "children"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    child_code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    first_name: Mapped[Optional[str]] = mapped_column(String(60), nullable=True, default="")
    father_name: Mapped[Optional[str]] = mapped_column(String(60), nullable=True, default="")
    surname: Mapped[Optional[str]] = mapped_column(String(60), nullable=True, default="")
    dob: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    dob_str: Mapped[Optional[str]] = mapped_column(String(12), nullable=True, default="")
    age: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    gender: Mapped[Optional[str]] = mapped_column(String(10), nullable=True, default="Male")
    position: Mapped[Optional[str]] = mapped_column(String(30), nullable=True, default="Student")
    standard: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, default="")
    address: Mapped[Optional[str]] = mapped_column(Text, nullable=True, default="")
    guardian_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    mobile_number: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, default="")
    uses_bus: Mapped[bool] = mapped_column(Boolean, default=False)
    bus_route: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, default="")
    zone: Mapped[Optional[str]] = mapped_column(String(80), nullable=True, default="")
    leader_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True, default="")
    bal_mandal_id: Mapped[int] = mapped_column(ForeignKey("bal_mandals.id"))
    face_photo: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    face_descriptor: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)

    bal_mandal = relationship("BalMandal", back_populates="children")
    attendances = relationship("Attendance", back_populates="child")


class Attendance(Base):
    __tablename__ = "attendance"
    __table_args__ = (
        UniqueConstraint("child_id", "attendance_date", "event_id", name="uq_child_date_event"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("children.id"))
    bal_mandal_id: Mapped[int] = mapped_column(ForeignKey("bal_mandals.id"))
    attendance_date: Mapped[date] = mapped_column(Date, index=True)
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)  # 1-12
    week_number: Mapped[int] = mapped_column(Integer)  # 1-5 within month
    scanned_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)
    scan_photo: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="present")
    marked_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    event_id: Mapped[Optional[int]] = mapped_column(ForeignKey("events.id"), nullable=True)

    child = relationship("Child", back_populates="attendances")
    bal_mandal = relationship("BalMandal", back_populates="attendances")
    event = relationship("Event", foreign_keys=[event_id])


class StoredPhoto(Base):
    __tablename__ = "stored_photos"

    filename: Mapped[str] = mapped_column(String(255), primary_key=True)
    data_b64: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(150))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True, default="")
    event_date: Mapped[date] = mapped_column(Date, index=True)
    event_time: Mapped[Optional[str]] = mapped_column(String(30), nullable=True, default="")
    event_end_time: Mapped[Optional[str]] = mapped_column(String(30), nullable=True, default="")
    attendance_start_time: Mapped[Optional[str]] = mapped_column(String(30), nullable=True, default="")
    attendance_end_time: Mapped[Optional[str]] = mapped_column(String(30), nullable=True, default="")
    event_type: Mapped[str] = mapped_column(String(50), default="Special Sabha")
    location: Mapped[Optional[str]] = mapped_column(String(150), nullable=True, default="")
    branch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("branches.id"), nullable=True)
    bal_mandal_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bal_mandals.id"), nullable=True)
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    target_role: Mapped[str] = mapped_column(String(30), default="all")  # all | branch_admin | sanchalak
    is_completed: Mapped[bool] = mapped_column(Boolean, default=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    completed_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)

    branch = relationship("Branch", foreign_keys=[branch_id])
    bal_mandal = relationship("BalMandal", foreign_keys=[bal_mandal_id])
    creator = relationship("User", foreign_keys=[created_by_id])
    completed_by = relationship("User", foreign_keys=[completed_by_id])

    @property
    def attendance_window_status(self) -> dict:
        """
        Dynamically calculates if attendance recording is live, upcoming, or expired (time's up).
        """
        if self.is_completed:
            return {
                "status": "completed",
                "label": "Event Completed",
                "badge_class": "bg-secondary text-white",
                "can_record": False,
            }

        start_t = (self.attendance_start_time or self.event_time or "").strip()
        end_t = (self.attendance_end_time or "").strip()

        today = ist_today()
        now = ist_now()

        if self.event_date > today:
            return {
                "status": "upcoming",
                "label": f"Upcoming ({self.event_date.strftime('%d %b')})",
                "badge_class": "bg-warning-subtle text-dark border",
                "can_record": False,
            }
        elif self.event_date < today:
            return {
                "status": "time_up",
                "label": "Event Passed",
                "badge_class": "bg-light text-muted border",
                "can_record": False,
            }

        # Event is today
        now_mins = now.hour * 60 + now.minute

        def parse_to_mins(t_str: str) -> Optional[int]:
            if not t_str:
                return None
            s = str(t_str).strip().upper()
            is_pm = "PM" in s
            is_am = "AM" in s
            s = s.replace("AM", "").replace("PM", "").strip()
            parts = s.split(":")
            if len(parts) < 2:
                return None
            try:
                h = int(parts[0])
                m = int(parts[1])
                if is_pm and h < 12:
                    h += 12
                elif is_am and h == 12:
                    h = 0
                return h * 60 + m
            except Exception:
                return None

        start_m = parse_to_mins(start_t)
        end_m = parse_to_mins(end_t)

        if start_m is None and end_m is None:
            return {
                "status": "live",
                "label": "Attendance Open Today",
                "badge_class": "bg-success text-white",
                "can_record": True,
            }

        s_val = start_m if start_m is not None else 0
        e_val = end_m if end_m is not None else (24 * 60 - 1)

        if now_mins < s_val:
            return {
                "status": "upcoming",
                "label": f"Opens at {start_t}",
                "badge_class": "bg-warning-subtle text-dark border border-warning",
                "can_record": False,
            }
        elif s_val <= now_mins <= e_val:
            label = f"Live Now (Open until {end_t})" if end_t else "Live Now (Attendance Open)"
            return {
                "status": "live",
                "label": label,
                "badge_class": "bg-success text-white",
                "can_record": True,
            }
        else:
            return {
                "status": "time_up",
                "label": "Attendance Closed (Time's Up)",
                "badge_class": "bg-secondary-subtle text-muted border",
                "can_record": False,
            }




class AppNotification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text, default="")
    notification_type: Mapped[str] = mapped_column(String(50), default="event_created")
    event_id: Mapped[Optional[int]] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), nullable=True)
    branch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("branches.id"), nullable=True)
    bal_mandal_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bal_mandals.id"), nullable=True)
    target_role: Mapped[str] = mapped_column(String(30), default="all")
    link_url: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, default="")
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    event = relationship("Event", foreign_keys=[event_id])
    branch = relationship("Branch", foreign_keys=[branch_id])
    bal_mandal = relationship("BalMandal", foreign_keys=[bal_mandal_id])
    creator = relationship("User", foreign_keys=[created_by_id])


class UserNotificationRead(Base):
    __tablename__ = "user_notification_reads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    notification_id: Mapped[int] = mapped_column(ForeignKey("notifications.id", ondelete="CASCADE"), index=True)
    read_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)


class BusRoute(Base):
    __tablename__ = "bus_routes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id", ondelete="CASCADE"), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)

    branch = relationship("Branch", foreign_keys=[branch_id])


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now, onupdate=ist_now)


class CourseFile(Base):
    __tablename__ = "course_files"

    filename: Mapped[str] = mapped_column(String(255), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(120), default="application/octet-stream")
    is_compressed: Mapped[bool] = mapped_column(Boolean, default=False)
    data_b64: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)


class CourseMaterial(Base):
    __tablename__ = "course_materials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(80), default="General")
    target_grade: Mapped[str] = mapped_column(String(60), default="All Grades")
    material_type: Mapped[str] = mapped_column(String(30), default="document")
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True, default="")
    file_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    original_filename: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    original_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    file_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_compressed: Mapped[bool] = mapped_column(Boolean, default=False)
    external_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True, default="")
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    creator = relationship("User", foreign_keys=[created_by_id])


class WhatsAppGroup(Base):
    __tablename__ = "whatsapp_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    branch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("branches.id", ondelete="CASCADE"), nullable=True, index=True)
    bal_mandal_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bal_mandals.id", ondelete="CASCADE"), nullable=True, index=True)
    audience: Mapped[str] = mapped_column(String(80), default="All Parents")
    invite_link: Mapped[str] = mapped_column(String(500), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)

    branch = relationship("Branch", foreign_keys=[branch_id])
    bal_mandal = relationship("BalMandal", foreign_keys=[bal_mandal_id])
    creator = relationship("User", foreign_keys=[created_by_id])


class BroadcastLog(Base):
    __tablename__ = "broadcast_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    template_type: Mapped[str] = mapped_column(String(40), default="custom")
    message: Mapped[str] = mapped_column(Text, default="")
    target_group_id: Mapped[Optional[int]] = mapped_column(ForeignKey("whatsapp_groups.id", ondelete="SET NULL"), nullable=True)
    target_label: Mapped[str] = mapped_column(String(200), default="Parents WhatsApp Group")
    branch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("branches.id", ondelete="SET NULL"), nullable=True)
    bal_mandal_id: Mapped[Optional[int]] = mapped_column(ForeignKey("bal_mandals.id", ondelete="SET NULL"), nullable=True)
    sent_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    sent_by_role: Mapped[str] = mapped_column(String(30), default="super_admin")
    channel: Mapped[str] = mapped_column(String(40), default="whatsapp_group")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=ist_now)

    sender = relationship("User", foreign_keys=[sent_by_id])
    group = relationship("WhatsAppGroup", foreign_keys=[target_group_id])
