import io
import os
import re
import secrets
import string
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo
import random
import bcrypt
import jwt
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, BeforeValidator, EmailStr, Field
from sqlalchemy import create_engine, text, bindparam
from sqlalchemy.exc import IntegrityError
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import smtplib
from email.message import EmailMessage
import hashlib
import stripe
# ==============================================================
# FILE LAYOUT
# ==============================================================
# 1. App setup & config
# 2. Auth dependencies (token checks, staff check, admin check)
# 3. Auth endpoints (login, signup, employee login, /me)
# 4. Flights (search, upcoming, details)
# 5. Planes & fares
# 6. Payments (mock processor)
# 7. Bookings (create)
# 8. Account page & cancellations
# 9. Staff tools (verify password, cancel/create flight, passenger list)
# 10. Reports (popular routes, frequent cities, Excel export)


# ==============================================================
# 1. APP SETUP & CONFIG
# ==============================================================

# Load .env from the same directory as main.py
load_dotenv()
security = HTTPBearer()
app = FastAPI()
FLIGHTS = []
DATABASE_URL = os.getenv("DATABASE_URL")
JWT_SECRET = os.getenv("JWT_SECRET")

stripe.api_key = os.getenv("STRIPE_SECRET_KEY")

if not stripe.api_key:
    raise ValueError("STRIPE_SECRET_KEY was not found in .env")

if not DATABASE_URL:
    raise ValueError("DATABASE_URL was not found in .env")

if not JWT_SECRET:
    raise ValueError("JWT_SECRET was not found in .env")

engine = create_engine(DATABASE_URL)

JWT_ALGORITHM = "HS256"


app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==============================================================
# 2. AUTH DEPENDENCIES (token checks, staff check)
# ==============================================================

optional_security = HTTPBearer(auto_error=False)   # no token = no error


def get_current_user_id(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> int:
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return int(payload["passenger_id"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except (jwt.InvalidTokenError, KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid token")


def get_optional_user_id(
    credentials: HTTPAuthorizationCredentials | None = Depends(optional_security),
) -> int | None:
    if credentials is None:
        return None
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return int(payload["passenger_id"])
    except (jwt.InvalidTokenError, KeyError, ValueError):
        return None                                  # bad/expired token = treated as logged out


def require_staff(user_id: int = Depends(get_current_user_id)) -> int:
    with engine.connect() as conn:
        result = conn.execute(
            text("""
                SELECT 1
                FROM staff
                WHERE passenger_id = :user_id
            """),
            {"user_id": user_id}
        ).first()

    if not result:
        raise HTTPException(
            status_code=403,
            detail="Staff access required"
        )

    return user_id


# AUTH-3: admin-only actions (cancel a flight, reports). staff.employee_type is
# 'staff' or 'admin'; travelers have no staff row at all. Both get 403.
def require_admin(user_id: int = Depends(get_current_user_id)) -> int:
    with engine.connect() as conn:
        result = conn.execute(
            text("""
                SELECT 1
                FROM staff
                WHERE passenger_id = :user_id AND employee_type = 'admin'
            """),
            {"user_id": user_id}
        ).first()

    if not result:
        raise HTTPException(
            status_code=403,
            detail="Admin access required"
        )

    return user_id


# ==============================================================
# 3. AUTH ENDPOINTS (login, signup, employee login, /me)
# ==============================================================

# Login request structure
class LoginRequest(BaseModel):
    email: EmailStr
    password: str


@app.post("/login")
def login(request: LoginRequest):

    # Find passenger by email
    with engine.connect() as connection:
        result = connection.execute(
            text("""
                SELECT id, email, password_hash, full_name
                FROM passenger
                WHERE email = :email
            """),
            {"email": request.email}
        ).fetchone()

    # Account doesn't exist
    if not result:
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password"
        )

    # Verify password using bcrypt
    if not bcrypt.checkpw(
        request.password.encode("utf-8"),
        result.password_hash.encode("utf-8")
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password"
        )

    # Generate JWT
    token = jwt.encode(
        {
            "passenger_id": result.id,
            "exp": datetime.now(timezone.utc) + timedelta(hours=24)
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM
    )

    return {
        "message": "Login successful",
        "token": token,
        "passenger": {
            "id": result.id,
            "email": result.email,
            "full_name": result.full_name
        }
    }


class SignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    full_name: str = Field(min_length=1, max_length=150)


@app.post("/signup")
def signup(request: SignupRequest):
    email = request.email.lower()
    hashed_password = bcrypt.hashpw(
        request.password.encode("utf-8"), bcrypt.gensalt()
    ).decode("utf-8")

    try:
        with engine.begin() as connection:      # begin() = auto-commit
            result = connection.execute(
                text("""
                    INSERT INTO passenger (email, password_hash, full_name)
                    VALUES (:email, :password_hash, :full_name)
                    RETURNING id, email, full_name
                """),
                {
                    "email": email,
                    "password_hash": hashed_password,
                    "full_name": request.full_name,
                },
            ).fetchone()
    except IntegrityError:
        raise HTTPException(status_code=400, detail="Email already registered")

    return {
        "message": "Signup successful",
        "passenger": {"id": result.id, "email": result.email, "full_name": result.full_name},
    }


class EmployeeLoginRequest(BaseModel):
    empId: str
    password: str


@app.post("/employee_login")
def employee_login(request: EmployeeLoginRequest):
    emp_id = request.empId.strip()

    with engine.connect() as connection:
        result = connection.execute(
            text("""
                SELECT p.id, p.password_hash,
                       s.employee_no, s.employee_type, p.email, p.full_name
                FROM passenger p
                JOIN staff s ON s.passenger_id = p.id
                WHERE s.employee_no = :empId
            """),
            {"empId": emp_id},
        ).fetchone()

    # Not found, not staff, or wrong password: same generic error
    if not result or not bcrypt.checkpw(
        request.password.encode("utf-8"),
        result.password_hash.encode("utf-8"),
    ):
        raise HTTPException(status_code=401, detail="Invalid employee number or password")

    token = jwt.encode(
        {
            "passenger_id": result.id,
            "employee_no": result.employee_no,
            "exp": datetime.now(timezone.utc) + timedelta(hours=24),
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )

    return {
        "message": "Login successful",
        "token": token,
        "employee": {
            "id": result.id,
            "employee_no": result.employee_no,
            "employee_type": result.employee_type,   # 'staff' or 'admin' (AUTH-3)
        },
        "passenger": {
            "id": result.id,
            "email": result.email,
            "full_name": result.full_name
        }
        
    }


@app.get("/me")
def me(passenger_id: int = Depends(get_current_user_id)):
    with engine.connect() as connection:
        result = connection.execute(
            text("""
                SELECT p.id, p.email, p.full_name, s.employee_type
                FROM passenger p
                LEFT JOIN staff s ON s.passenger_id = p.id
                WHERE p.id = :id
            """),
            {"id": passenger_id},
        ).fetchone()
    if not result:
        raise HTTPException(status_code=404, detail="Passenger not found")
    # employee_type is None for travelers, 'staff' or 'admin' for employees
    return {"id": result.id, "email": result.email, "full_name": result.full_name,
            "employee_type": result.employee_type}


# ==============================================================
# 4. FLIGHTS (search, upcoming, details)
# ==============================================================

FLIGHT_SQL = """
SELECT f.id, f.flight_no,
       o.city AS from_city, f.origin      AS from_code,
       d.city AS to_city,   f.destination AS to_code,
       f.depart_at, f.arrive_at,
       f.premium_fare_cents, f.standard_fare_cents, f.economy_fare_cents,
       COUNT(*) FILTER (WHERE s.tier = 'premium'  AND ps.id IS NULL) AS premium_left,
       COUNT(*) FILTER (WHERE s.tier = 'standard' AND ps.id IS NULL) AS standard_left,
       COUNT(*) FILTER (WHERE s.tier = 'economy'  AND ps.id IS NULL) AS economy_left,
              EXISTS (SELECT 1 FROM passenger_seat b
               WHERE b.flight_id = f.id AND b.passenger_id = :user_id
                 AND b.status = 'confirmed') AS is_booked
FROM flight f
JOIN airport o ON o.code = f.origin
JOIN airport d ON d.code = f.destination
JOIN seat s    ON s.plane_id = f.plane_id
LEFT JOIN passenger_seat ps
       ON ps.flight_id = f.id AND ps.seat_id = s.id AND ps.status = 'confirmed'
WHERE f.status = 'scheduled' AND f.depart_at >= now()
  {extra}
GROUP BY f.id, o.city, d.city
{having}
ORDER BY f.depart_at
LIMIT :limit
"""


# extra  = more conditions for WHERE (checked on each flight row before grouping)
# having = conditions on the per-flight seat counts (checked after GROUP BY)
# Both must be fixed SQL written in this file; user input only ever goes in **params.
def query_flights(extra: str = "", having: str = "", **params):
    params.setdefault("limit", 100)
    with engine.connect() as conn:
        rows = conn.execute(
            text(FLIGHT_SQL.format(extra=extra, having=having)), params
        ).mappings().all()
    return [
        {
            "id": r["id"],
            "flight_no": r["flight_no"],
            "from": r["from_city"], "from_code": r["from_code"],
            "to": r["to_city"],     "to_code": r["to_code"],
            "depart_at": r["depart_at"],
            "arrive_at": r["arrive_at"],
            "fares_cents": {
                "premium": r["premium_fare_cents"],
                "standard": r["standard_fare_cents"],
                "economy": r["economy_fare_cents"],
            },
            "seats_available": {
                "premium": r["premium_left"],
                "standard": r["standard_left"],
                "economy": r["economy_left"],
            },
        }
        for r in rows
    ]


UPCOMING_SQL = """
SELECT ps.id AS booking_id, ps.booking_ref, ps.traveler_name,
       ps.total_cents, ps.checked_bags, ps.checked_in_at,
       s.seat_no, s.tier, 
       f.id AS flight_id, f.flight_no, f.status AS flight_status,
       f.depart_at, f.arrive_at,
       o.city AS from_city, f.origin      AS from_code,
       d.city AS to_city,   f.destination AS to_code
FROM passenger_seat ps
JOIN flight f   ON f.id = ps.flight_id
JOIN seat s     ON s.id = ps.seat_id
JOIN airport o  ON o.code = f.origin
JOIN airport d  ON d.code = f.destination
WHERE ps.passenger_id = :user_id
  AND ps.status = 'confirmed'
  AND f.depart_at >= now()
ORDER BY f.depart_at
LIMIT :limit
"""


@app.get("/flights/upcoming")
def upcoming_flights(user_id: int = Depends(get_current_user_id), limit: int = 10):
    with engine.connect() as conn:
        rows = conn.execute(
            text(UPCOMING_SQL), {"user_id": user_id, "limit": limit}
        ).mappings().all()
    return [
        {
            "booking_id": r["booking_id"],
            "booking_ref": r["booking_ref"],
            "traveler_name": r["traveler_name"],
            "seat_no": r["seat_no"],
            "tier": r["tier"],
            "total_cents": r["total_cents"],
            "checked_bags": r["checked_bags"],
            "checked_in": r["checked_in_at"] is not None,
            "flight_id": r["flight_id"],
            "flight_no": r["flight_no"],
            "flight_status": r["flight_status"],
            "from": r["from_city"], "from_code": r["from_code"],
            "to": r["to_city"],     "to_code": r["to_code"],
            "depart_at": r["depart_at"],
            "arrive_at": r["arrive_at"],
        }
        for r in rows
    ]


# ---------- UI-2: search filters ----------

# The homepage sends every filter on every search, using "" for "not set".
# This turns "" into None before FastAPI validates the value, so blank = no filter.
def _blank_to_none(value):
    if isinstance(value, str) and value.strip() == "":
        return None
    return value


BlankIsNone = BeforeValidator(_blank_to_none)

# Homepage "Departure" dropdown -> local departure time window at the origin airport
# (start inclusive, end exclusive). Together the three cover the whole day.
DEPARTURE_WINDOWS = {
    "morning":   (None,         time(12, 0)),   # before 12:00
    "afternoon": (time(12, 0),  time(17, 0)),   # 12:00 - 16:59
    "evening":   (time(17, 0),  None),          # 17:00 onwards
}

SEAT_TIERS = {"premium", "standard", "economy"}


@app.get("/flights/search")
def search_flights(
    from_code: Annotated[str, Query(alias="from")],
    to: str,
    departure_date: Annotated[date | None, BlankIsNone] = None,
    flex_days: int = 7,
    max_price: Annotated[Decimal | None, BlankIsNone] = None,  # dollars
    departure_time: Annotated[str | None, BlankIsNone] = None,
    seat_tier: Annotated[str | None, BlankIsNone] = None,
    direct_only: str | None = None,   # accepted but ignored: every flight in this system is direct
    user_id: int = Depends(get_current_user_id),
):
    where = [
        "AND f.origin = :origin AND f.destination = :dest",
        """AND (CAST(:day AS date) IS NULL
                OR (f.depart_at AT TIME ZONE o.timezone)::date
                    BETWEEN CAST(:day AS date) - CAST(:flex AS integer)
                        AND CAST(:day AS date) + CAST(:flex AS integer))""",
    ]
    having = ""
    params = {
        "origin": from_code.upper(),
        "dest": to.upper(),
        "day": departure_date,
        "flex": flex_days,
        "user_id": user_id,
    }

    # Seat tier: "Any" (or blank) = no tier filter. Case-insensitive ("Economy" works).
    tier = seat_tier.strip().lower() if seat_tier else None
    if tier == "any":
        tier = None
    if tier is not None and tier not in SEAT_TIERS:
        raise HTTPException(status_code=422, detail="seat_tier must be Any, premium, standard or economy")

    if tier is not None:
        # "Has at least one free seat in this tier" is a per-flight seat COUNT,
        # which only exists after GROUP BY, so it has to go in HAVING, not WHERE.
        having = "HAVING COUNT(*) FILTER (WHERE s.tier = :tier AND ps.id IS NULL) > 0"
        params["tier"] = tier

    # Max price: the UI sends dollars; fares are stored in cents.
    if max_price is not None and (not max_price.is_finite() or max_price < 0):
        raise HTTPException(status_code=422, detail="max_price must be a number of dollars, 0 or more")
    if max_price is not None:
        params["max_cents"] = int(max_price)
        if tier is None:
            # No tier chosen: the flight matches if its cheapest fare fits the budget
            where.append("""AND LEAST(f.premium_fare_cents, f.standard_fare_cents,
                                   f.economy_fare_cents) <= :max_cents""")
        else:
            # Tier chosen: compare against that tier's fare (column picked by a fixed CASE)
            where.append("""AND CASE :tier WHEN 'premium'  THEN f.premium_fare_cents
                                      WHEN 'standard' THEN f.standard_fare_cents
                                      ELSE f.economy_fare_cents END <= :max_cents""")

    # Departure time: local time at the ORIGIN airport (a 9:00 YVR flight is "morning"
    # even though it is 12:00 in Toronto). Accepts Morning/Afternoon/Evening from the
    # dropdown, or an exact "HH:MM" meaning "departs at or after this time".
    if departure_time is not None and departure_time.strip().lower() != "any":
        key = departure_time.strip().lower()
        if key in DEPARTURE_WINDOWS:
            dep_from, dep_to = DEPARTURE_WINDOWS[key]
        else:
            try:
                dep_from, dep_to = time.fromisoformat(key), None
            except ValueError:
                raise HTTPException(
                    status_code=422,
                    detail="departure_time must be Any, Morning, Afternoon, Evening or HH:MM",
                )
        if dep_from is not None:
            where.append("AND (f.depart_at AT TIME ZONE o.timezone)::time >= :dep_from")
            params["dep_from"] = dep_from
        if dep_to is not None:
            where.append("AND (f.depart_at AT TIME ZONE o.timezone)::time < :dep_to")
            params["dep_to"] = dep_to

    return query_flights(extra="\n  ".join(where), having=having, **params)

@app.get("/flights/round-trip-search")
def search_round_trip(
    from_code: Annotated[str, Query(alias="from")],
    to: str,
    departure_date: date,
    return_date: date,
    user_id: int = Depends(get_current_user_id),
):
    if return_date <= departure_date:
        raise HTTPException(
            status_code=400,
            detail="Return date must be after departure date"
        )

    outbound = search_flights(
        from_code=from_code,
        to=to,
        departure_date=departure_date,
        flex_days=0,
        user_id=user_id,
    )

    inbound = search_flights(
        from_code=to,
        to=from_code,
        departure_date=return_date,
        flex_days=0,
        user_id=user_id,
    )

    return {
        "outbound": outbound,
        "return": inbound,
    }

FLIGHT_DETAIL_SQL = """
SELECT f.id, f.flight_no, f.status, f.plane_id, f.depart_at, f.arrive_at,
       f.premium_fare_cents, f.standard_fare_cents, f.economy_fare_cents,
       o.code AS from_code, o.city AS from_city, o.name AS from_airport, o.timezone AS from_tz,
       d.code AS to_code, d.city AS to_city, d.name AS to_airport, d.timezone AS to_tz,
       p.model AS plane_model, p.total_seats,
       p.seat_columns AS total_columns, p.seat_layout
FROM flight f
JOIN airport o ON o.code = f.origin
JOIN airport d ON d.code = f.destination
JOIN plane p ON p.id = f.plane_id
WHERE f.id = :flight_id
"""


FLIGHT_SEATS_SQL = """
SELECT s.id AS seat_id, s.seat_no, s.tier, (ps.id IS NULL) AS available
FROM flight f
JOIN seat s ON s.plane_id = f.plane_id
LEFT JOIN passenger_seat ps
       ON ps.flight_id = f.id AND ps.seat_id = s.id AND ps.status = 'confirmed'
WHERE f.id = :flight_id
ORDER BY length(s.seat_no), s.seat_no
"""


MY_BOOKINGS_SQL = """
SELECT ps.id AS booking_id, ps.booking_ref, ps.traveler_name, ps.seat_id,
       s.seat_no, s.tier, ps.total_cents, ps.checked_bags, ps.checked_in_at
FROM passenger_seat ps
JOIN seat s ON s.id = ps.seat_id
WHERE ps.flight_id = :flight_id AND ps.passenger_id = :user_id AND ps.status = 'confirmed'
ORDER BY ps.id
"""


@app.get("/flights/{flight_id}")
def get_flight(flight_id: int, user_id: int | None = Depends(get_optional_user_id)):
    with engine.connect() as conn:
        f = conn.execute(text(FLIGHT_DETAIL_SQL), {"flight_id": flight_id}).mappings().first()
        if not f:
            raise HTTPException(status_code=404, detail="Flight not found")
        seats = conn.execute(text(FLIGHT_SEATS_SQL), {"flight_id": flight_id}).mappings().all()
        my_bookings = []
        if user_id is not None:
            my_bookings = conn.execute(
                text(MY_BOOKINGS_SQL), {"flight_id": flight_id, "user_id": user_id}
            ).mappings().all()

    my_seat_ids = {b["seat_id"] for b in my_bookings}
    available = {"premium": 0, "standard": 0, "economy": 0}
    for s in seats:
        if s["available"]:
            available[s["tier"]] += 1

    return {
        "id": f["id"],
        "flight_no": f["flight_no"],
        "status": f["status"],
        "from": f["from_city"], "from_code": f["from_code"],
        "from_airport": f["from_airport"], "from_timezone": f["from_tz"],
        "to": f["to_city"], "to_code": f["to_code"],
        "to_airport": f["to_airport"], "to_timezone": f["to_tz"],
        "depart_at": f["depart_at"],
        "arrive_at": f["arrive_at"],
        "duration_minutes": int((f["arrive_at"] - f["depart_at"]).total_seconds() // 60),
        "plane_id": f["plane_id"],
        "plane": {"plane_id": f["plane_id"], "model": f["plane_model"], "total_seats": f["total_seats"]},
        "seat_layout": f["seat_layout"],
        "total_columns": f["total_columns"],
        "fares_cents": {
            "premium": f["premium_fare_cents"],
            "standard": f["standard_fare_cents"],
            "economy": f["economy_fare_cents"],
        },
        "seats_available": available,
        "is_booked": len(my_bookings) > 0,
        "my_bookings": [
            {
                "booking_id": b["booking_id"],
                "booking_ref": b["booking_ref"],
                "traveler_name": b["traveler_name"],
                "seat_no": b["seat_no"],
                "tier": b["tier"],
                "total_cents": b["total_cents"],
                "checked_bags": b["checked_bags"],
                "checked_in": b["checked_in_at"] is not None,
            }
            for b in my_bookings
        ],
        "seats": [
            {
                "id": s["seat_id"],
                "seat_no": s["seat_no"],
                "tier": s["tier"],
                "available": s["available"],
                "mine": s["seat_id"] in my_seat_ids,
            }
            for s in seats
        ],
    }


# ==============================================================
# 5. PLANES & FARES
# ==============================================================

# ---------- 1. All plane types ----------
PLANES_SQL = """
SELECT p.id, p.model, p.total_seats,
       p.premium_fare_per_minute, p.standard_fare_per_minute, p.economy_fare_per_minute,
       COUNT(s.id) FILTER (WHERE s.tier = 'premium')  AS premium_seats,
       COUNT(s.id) FILTER (WHERE s.tier = 'standard') AS standard_seats,
       COUNT(s.id) FILTER (WHERE s.tier = 'economy')  AS economy_seats
FROM plane p
LEFT JOIN seat s ON s.plane_id = p.id
GROUP BY p.id
ORDER BY p.model, p.id
"""


@app.get("/planes")
def get_planes():
    with engine.connect() as conn:
        rows = conn.execute(text(PLANES_SQL)).mappings().all()
    return [
        {
            "id": r["id"],
            "model": r["model"],
            "total_seats": r["total_seats"],
            "seats_by_tier": {
                "premium": r["premium_seats"],
                "standard": r["standard_seats"],
                "economy": r["economy_seats"],
            },
            "fare_per_minute": {
                "premium": float(r["premium_fare_per_minute"]),
                "standard": float(r["standard_fare_per_minute"]),
                "economy": float(r["economy_fare_per_minute"]),
            },
        }
        for r in rows
    ]


# ---------- 2. Fare calculator ----------
FARE_CALC_SQL = """
WITH t AS (
    SELECT EXTRACT(EPOCH FROM (CAST(:arrive AS timestamptz) - CAST(:depart AS timestamptz))) / 60 AS mins
)
SELECT p.id, p.model, t.mins,
       ROUND(t.mins * p.premium_fare_per_minute)  AS premium,
       ROUND(t.mins * p.standard_fare_per_minute) AS standard,
       ROUND(t.mins * p.economy_fare_per_minute)  AS economy
FROM plane p, t
WHERE p.id = :plane_id
"""


@app.get("/fares/calculate")
def calculate_fares(plane_id: int, depart_at: datetime, arrive_at: datetime):
    if arrive_at <= depart_at:
        raise HTTPException(status_code=400, detail="arrive_at must be after depart_at")

    with engine.connect() as conn:
        r = conn.execute(
            text(FARE_CALC_SQL),
            {"plane_id": plane_id, "depart": depart_at, "arrive": arrive_at},
        ).mappings().first()

    if not r:
        raise HTTPException(status_code=404, detail="Plane not found")

    return {
        "plane_id": r["id"],
        "model": r["model"],
        "duration_minutes": int(round(r["mins"])),
        "fares_cents": {
            "premium": int(r["premium"]),
            "standard": int(r["standard"]),
            "economy": int(r["economy"]),
        },
    }


# ==============================================================
# 6. PAYMENTS (mock processor)
# ==============================================================
class TravelerIn(BaseModel):
    seat_no: str = Field(min_length=1, max_length=3)
    return_seat_no: str | None = Field(default=None, max_length=3)
    full_name: str = Field(min_length=1, max_length=150)
    passport_no: str = Field(min_length=1, max_length=40)
    checked_bags: int = Field(default=0, ge=0, le=1)

class PaymentIntentRequest(BaseModel):
    flight_id: int
    return_flight_id: int | None = None
    travelers: list[TravelerIn] = Field(min_length=1, max_length=9)


@app.post("/payments/create-intent")
def create_payment_intent(
    req: PaymentIntentRequest,
    user_id: int = Depends(get_current_user_id),
):
    if req.return_flight_id == req.flight_id:
        raise HTTPException(
            status_code=400,
            detail="Outbound and return flights must be different"
        )

    if req.return_flight_id and any(
        not traveler.return_seat_no for traveler in req.travelers
    ):
        raise HTTPException(
            status_code=400,
            detail="Every traveler must select a return seat"
        )

    try:
        with engine.begin() as conn:
            _, _, outbound_total = calculate_leg_total(
                conn,
                req.flight_id,
                req.travelers,
            )

            return_total = 0

            if req.return_flight_id:
                return_travelers = [
                    traveler.model_copy(
                        update={"seat_no": traveler.return_seat_no}
                    )
                    for traveler in req.travelers
                ]

                _, _, return_total = calculate_leg_total(
                    conn,
                    req.return_flight_id,
                    return_travelers,
                )

                times = conn.execute(
                    text("""
                        SELECT
                            (SELECT arrive_at FROM flight WHERE id = :outbound)
                                AS outbound_arrival,
                            (SELECT depart_at FROM flight WHERE id = :inbound)
                                AS return_departure
                    """),
                    {
                        "outbound": req.flight_id,
                        "inbound": req.return_flight_id,
                    },
                ).mappings().first()

                if times["return_departure"] <= times["outbound_arrival"]:
                    raise HTTPException(
                        status_code=400,
                        detail="Return flight must depart after outbound arrival"
                    )

        total = outbound_total + return_total

        intent = stripe.PaymentIntent.create(
            amount=total*100,
            currency="cad",
            automatic_payment_methods={"enabled": True},
            metadata={
                "passenger_id": str(user_id),
                "flight_id": str(req.flight_id),
                "return_flight_id": (
                    str(req.return_flight_id)
                    if req.return_flight_id else ""
                ),
                "total_cents": str(total*100),
            },
        )

        return {
            "client_secret": intent.client_secret,
            "payment_intent_id": intent.id,
            "total_cents": total,
        }

    except stripe.StripeError as error:
        raise HTTPException(
            status_code=502,
            detail=f"Payment provider error: {str(error)}"
        )
    
# ---------- Mock payment processor ----------

PAYMENT_SECRET = JWT_SECRET + "-payments"  # separate key so payment tokens can't be used to log in



def luhn_ok(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def card_brand(number: str) -> str:
    if number.startswith("4"):
        return "Visa"
    if number[:2] in {"51", "52", "53", "54", "55"}:
        return "Mastercard"
    if number[:2] in {"34", "37"}:
        return "Amex"
    return "Card"


def verify_payment_token(token: str, user_id: int) -> dict:
    try:
        payload = jwt.decode(token, PAYMENT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=402, detail="Payment expired or invalid. Please re-enter your card.")
    if payload.get("payer_id") != user_id:
        raise HTTPException(status_code=402, detail="Payment does not match this account")
    return payload


# ==============================================================
# 7. BOOKINGS (create)
# ==============================================================

# ---------- Bookings ----------

BOOKING_TAX_PERCENT = 13
BOOKING_BAG_CENTS = 15

class BookingRequest(BaseModel):
    flight_id: int
    return_flight_id: int | None = None
    payment_intent_id: str = Field(min_length=1)
    travelers: list[TravelerIn] = Field(min_length=1, max_length=9)

def new_booking_ref() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(6))

def calculate_leg_total(conn, flight_id: int, travelers: list[TravelerIn]):
    flight = conn.execute(
        text("""
            SELECT id, plane_id,
                   premium_fare_cents,
                   standard_fare_cents,
                   economy_fare_cents
            FROM flight
            WHERE id = :id
              AND status = 'scheduled'
              AND depart_at > now()
            FOR UPDATE
        """),
        {"id": flight_id},
    ).mappings().first()

    if not flight:
        raise HTTPException(
            status_code=404,
            detail=f"Flight {flight_id} is unavailable"
        )

    fares = {
        "premium": flight["premium_fare_cents"],
        "standard": flight["standard_fare_cents"],
        "economy": flight["economy_fare_cents"],
    }

    total = 0
    selected_seats = []

    for traveler in travelers:
        seat = conn.execute(
            text("""
                SELECT id, tier
                FROM seat
                WHERE plane_id = :plane_id
                  AND seat_no = :seat_no
            """),
            {
                "plane_id": flight["plane_id"],
                "seat_no": traveler.seat_no,
            },
        ).mappings().first()

        if not seat:
            raise HTTPException(
                status_code=400,
                detail=f"Seat {traveler.seat_no} does not exist"
            )

        taken = conn.execute(
            text("""
                SELECT 1
                FROM passenger_seat
                WHERE flight_id = :flight_id
                  AND seat_id = :seat_id
                  AND status = 'confirmed'
            """),
            {
                "flight_id": flight_id,
                "seat_id": seat["id"],
            },
        ).first()

        if taken:
            raise HTTPException(
                status_code=409,
                detail=f"Seat {traveler.seat_no} is no longer available"
            )

        fare = fares[seat["tier"]]
        tax = (fare * BOOKING_TAX_PERCENT + 50) // 100
        bag_fee = traveler.checked_bags * BOOKING_BAG_CENTS
        total += fare + tax + bag_fee

        selected_seats.append({
            "seat_id": seat["id"],
            "seat_no": traveler.seat_no,
            "fare": fare,
            "tax": tax,
            "bag_fee": bag_fee,
            "total": fare + tax + bag_fee,
            "traveler": traveler,
        })

    return flight, selected_seats, total

@app.post("/bookings")
def create_booking(
    req: BookingRequest,
    user_id: int = Depends(get_current_user_id),
):
    if req.return_flight_id == req.flight_id:
        raise HTTPException(
            status_code=400,
            detail="Outbound and return flights must be different"
        )

    if req.return_flight_id and any(
        not traveler.return_seat_no for traveler in req.travelers
    ):
        raise HTTPException(
            status_code=400,
            detail="Every traveler must select a return seat"
        )

    # Retrieve and verify the Stripe payment before creating bookings.
    try:
        payment = stripe.PaymentIntent.retrieve(req.payment_intent_id)
        print("PAYMENT INTENT ID:", payment.id)
        print("PAYMENT STATUS:", payment.status)
        print("PAYMENT AMOUNT:", payment.amount)
        print("PAYMENT RECEIVED:", payment.amount_received)
        print("PAYMENT METADATA:", payment.metadata.to_dict())
        print("REQUEST FLIGHT ID:", req.flight_id)
        print("REQUEST RETURN FLIGHT ID:", req.return_flight_id)
        print("REQUEST PAYMENT ID:", req.payment_intent_id)
        print("USER ID:", user_id)
        payment_metadata = payment.metadata.to_dict()
    except stripe.StripeError:
        raise HTTPException(
            status_code=402,
            detail="Unable to verify payment with Stripe"
        )

    if payment.status != "succeeded":
        raise HTTPException(
            status_code=402,
            detail="Payment has not been completed"
        )

    if str(payment_metadata.get("passenger_id")) != str(user_id):
        raise HTTPException(
            status_code=402,
            detail="Payment does not belong to this account"
        )

    if payment_metadata.get("flight_id") != str(req.flight_id):
        raise HTTPException(
            status_code=402,
            detail="Payment does not match the selected outbound flight"
        )

    expected_return = (
        str(req.return_flight_id)
        if req.return_flight_id else ""
    )

    if payment_metadata.get("return_flight_id", "") != expected_return:
        raise HTTPException(
            status_code=402,
            detail="Payment does not match the selected return flight"
        )

    # Use the Stripe PaymentIntent ID as the payment reference.
    payment_ref = payment.id

    created = []

    try:
        with engine.begin() as conn:

            # Calculate outbound flight pricing and validate seats.
            outbound_flight, outbound_seats, outbound_total = (
                calculate_leg_total(
                    conn,
                    req.flight_id,
                    req.travelers
                )
            )

            return_flight = None
            return_seats = []
            return_total = 0

            # Calculate return flight pricing and validate return seats.
            if req.return_flight_id:
                return_travelers = [
                    traveler.model_copy(
                        update={"seat_no": traveler.return_seat_no}
                    )
                    for traveler in req.travelers
                ]

                return_flight, return_seats, return_total = (
                    calculate_leg_total(
                        conn,
                        req.return_flight_id,
                        return_travelers
                    )
                )

                if return_flight["id"] == outbound_flight["id"]:
                    raise HTTPException(
                        status_code=400,
                        detail="Invalid return flight"
                    )

                # Ensure the return flight departs after outbound arrival.
                times = conn.execute(
                    text("""
                        SELECT
                            (SELECT arrive_at
                             FROM flight
                             WHERE id = :outbound) AS outbound_arrival,

                            (SELECT depart_at
                             FROM flight
                             WHERE id = :inbound) AS return_departure
                    """),
                    {
                        "outbound": req.flight_id,
                        "inbound": req.return_flight_id,
                    },
                ).mappings().first()

                if times["return_departure"] <= times["outbound_arrival"]:
                    raise HTTPException(
                        status_code=400,
                        detail="Return flight must depart after the outbound flight arrives"
                    )

            # Calculate the complete booking total on the backend.
            expected_total = outbound_total + return_total

            # Stripe amounts are stored in cents.
            if payment.amount_received != expected_total*100:
                raise HTTPException(
                    status_code=402,
                    detail="Payment amount does not match the booking total"
                )

            # Create one itinerary for the complete purchase.
            itinerary = conn.execute(
                text("""
                    INSERT INTO itinerary (
                        passenger_id,
                        payment_ref,
                        total_cents
                    )
                    VALUES (
                        :pid,
                        :payment_ref,
                        :total
                    )
                    RETURNING id
                """),
                {
                    "pid": user_id,
                    "payment_ref": payment_ref,
                    "total": expected_total,
                },
            ).scalar_one()

            def insert_leg(flight_id, seats):
                for item in seats:
                    traveler = item["traveler"]
                    booking_ref = new_booking_ref()

                    conn.execute(
                        text("""
                            INSERT INTO passenger_seat (
                                booking_ref,
                                passenger_id,
                                flight_id,
                                seat_id,
                                traveler_name,
                                base_fare_cents,
                                taxes_cents,
                                fees_cents,
                                checked_bags,
                                bag_fees_cents,
                                total_cents,
                                payment_ref,
                                itinerary_id,
                                status
                            )
                            VALUES (
                                :ref, :pid, :fid, :sid, :name,
                                :base, :tax, 0, :bags, :bag_fee,
                                :total, :payment_ref, :itinerary_id,
                                'confirmed'
                            )
                        """),
                        {
                            "ref": booking_ref,
                            "pid": user_id,
                            "fid": flight_id,
                            "sid": item["seat_id"],
                            "name": traveler.full_name.strip(),
                            "base": item["fare"],
                            "tax": item["tax"],
                            "bags": traveler.checked_bags,
                            "bag_fee": item["bag_fee"],
                            "total": item["total"],
                            "payment_ref": payment_ref,
                            "itinerary_id": itinerary,
                        },
                    )

                    created.append({
                        "flight_id": flight_id,
                        "booking_ref": booking_ref,
                        "seat_no": item["seat_no"],
                        "total_cents": item["total"],
                    })

            # Insert outbound bookings.
            insert_leg(req.flight_id, outbound_seats)

            # Insert return bookings if this is a round trip.
            if req.return_flight_id:
                insert_leg(req.return_flight_id, return_seats)

    except IntegrityError:
        raise HTTPException(
            status_code=409,
            detail="A selected seat was just taken. Please choose another seat."
        )

    return {
        "message": "Booking confirmed",
        "itinerary_id": itinerary,
        "payment_ref": payment_ref,
        "total_cents": expected_total,
        "bookings": created,
    }


# ==============================================================
# 8. ACCOUNT PAGE & CANCELLATIONS
# ==============================================================

# ---------- Account page + cancellations ----------

def refund_policy(total_cents: int, created_at: datetime, depart_at: datetime, now: datetime):
    """Returns (refund_cents, percent)."""
    if now >= depart_at:
        pct = 0
    elif now <= created_at + timedelta(hours=24):
        pct = 100
    elif depart_at - now >= timedelta(hours=48):
        pct = 80
    else:
        pct = 0
    return total_cents * pct // 100, pct


ACCOUNT_UPCOMING_SQL = """
SELECT ps.id AS booking_id, ps.booking_ref, ps.total_cents, ps.created_at,
       s.seat_no, s.tier,
       f.id AS flight_id, f.flight_no, f.depart_at,
       f.origin AS from_code, f.destination AS to_code, o.timezone AS from_tz
FROM passenger_seat ps
JOIN flight f  ON f.id = ps.flight_id
JOIN seat s    ON s.id = ps.seat_id
JOIN airport o ON o.code = f.origin
WHERE ps.passenger_id = :uid AND ps.status = 'confirmed' AND f.depart_at >= now()
ORDER BY f.depart_at, f.id, length(s.seat_no), s.seat_no
"""


ACCOUNT_HISTORY_SQL = """
SELECT f.id AS flight_id, f.flight_no, f.depart_at,
       f.origin AS from_code, f.destination AS to_code, o.timezone AS from_tz,
       string_agg(s.seat_no, ', ' ORDER BY length(s.seat_no), s.seat_no) AS seats
FROM passenger_seat ps
JOIN flight f  ON f.id = ps.flight_id
JOIN seat s    ON s.id = ps.seat_id
JOIN airport o ON o.code = f.origin
WHERE ps.passenger_id = :uid AND ps.status = 'confirmed' AND f.depart_at < now()
GROUP BY f.id, o.timezone
ORDER BY f.depart_at DESC
LIMIT 50
"""


# FLT-2: bookings the airline cancelled (flight cancelled by staff), with the refund.
# Only flights scheduled from 30 days ago onward, so old notices don't pile up forever.
ACCOUNT_AIRLINE_CANCELLED_SQL = """
SELECT ps.id AS booking_id, ps.booking_ref, ps.total_cents, ps.refund_cents, ps.cancelled_at,
       s.seat_no, s.tier,
       f.id AS flight_id, f.flight_no, f.depart_at,
       f.origin AS from_code, f.destination AS to_code, o.timezone AS from_tz
FROM passenger_seat ps
JOIN flight f  ON f.id = ps.flight_id
JOIN seat s    ON s.id = ps.seat_id
JOIN airport o ON o.code = f.origin
WHERE ps.passenger_id = :uid
  AND ps.status = 'cancelled'
  AND ps.cancel_reason = 'flight_cancelled'
  AND f.depart_at >= now() - interval '30 days'
ORDER BY f.depart_at, f.id, length(s.seat_no), s.seat_no
"""


@app.get("/account/overview")
def account_overview(user_id: int = Depends(get_current_user_id)):
    now = datetime.now(timezone.utc)
    with engine.connect() as conn:
        upcoming = conn.execute(text(ACCOUNT_UPCOMING_SQL), {"uid": user_id}).mappings().all()
        history = conn.execute(text(ACCOUNT_HISTORY_SQL), {"uid": user_id}).mappings().all()
        airline_cancelled = conn.execute(
            text(ACCOUNT_AIRLINE_CANCELLED_SQL), {"uid": user_id}
        ).mappings().all()
        taken = conn.execute(
            text("""
                SELECT COUNT(DISTINCT ps.flight_id)
                FROM passenger_seat ps JOIN flight f ON f.id = ps.flight_id
                WHERE ps.passenger_id = :uid AND ps.status = 'confirmed' AND f.depart_at < now()
            """),
            {"uid": user_id},
        ).scalar()

    upcoming_out = []
    for r in upcoming:
        refund, pct = refund_policy(r["total_cents"], r["created_at"], r["depart_at"], now)
        upcoming_out.append({
            "booking_id": r["booking_id"],
            "booking_ref": r["booking_ref"],
            "flight_id": r["flight_id"],
            "flight_no": r["flight_no"],
            "from_code": r["from_code"], "to_code": r["to_code"],
            "from_timezone": r["from_tz"],
            "depart_at": r["depart_at"],
            "seat_no": r["seat_no"],
            "tier": r["tier"],
            "total_cents": r["total_cents"],
            "refund_cents": refund,
            "refund_percent": pct,
        })

    return {
        "total_flights_taken": taken or 0,
        "upcoming": upcoming_out,
        "airline_cancelled": [
            {
                "booking_id": r["booking_id"],
                "booking_ref": r["booking_ref"],
                "flight_id": r["flight_id"],
                "flight_no": r["flight_no"],
                "from_code": r["from_code"], "to_code": r["to_code"],
                "from_timezone": r["from_tz"],
                "depart_at": r["depart_at"],
                "seat_no": r["seat_no"],
                "tier": r["tier"],
                "total_cents": r["total_cents"],
                "refund_cents": r["refund_cents"],
                "cancelled_at": r["cancelled_at"],
            }
            for r in airline_cancelled
        ],
        "history": [
            {
                "flight_id": r["flight_id"],
                "flight_no": r["flight_no"],
                "from_code": r["from_code"], "to_code": r["to_code"],
                "from_timezone": r["from_tz"],
                "depart_at": r["depart_at"],
                "seats": r["seats"],
            }
            for r in history
        ],
    }


class CancelRequest(BaseModel):
    booking_ids: list[int] = Field(min_length=1, max_length=20)



@app.post("/bookings/cancel")
def cancel_bookings(
    req: CancelRequest,
    user_id: int = Depends(get_current_user_id)
):
    now = datetime.now(timezone.utc)
    ids = sorted(set(req.booking_ids))

    if not ids:
        raise HTTPException(status_code=400, detail="No bookings selected")

    select_stmt = text("""
        SELECT
            ps.id,
            ps.booking_ref,
            ps.total_cents,
            ps.payment_ref,
            ps.created_at,
            ps.traveler_name,
            p.email,
            f.flight_no,
            f.origin,
            f.destination,
            f.depart_at,
            o.city AS origin_city,
            d.city AS destination_city,
            s.seat_no
        FROM passenger_seat ps
        JOIN passenger p ON p.id = ps.passenger_id
        JOIN flight f ON f.id = ps.flight_id
        JOIN airport o ON o.code = f.origin
        JOIN airport d ON d.code = f.destination
        JOIN seat s ON s.id = ps.seat_id
        WHERE ps.id IN :ids
          AND ps.passenger_id = :uid
          AND ps.status = 'confirmed'
        FOR UPDATE OF ps
    """).bindparams(bindparam("ids", expanding=True))

    total_refund = 0
    refund_emails = []
    refund_items = []
    stripe_refund_id = None
    stripe_refund_status = None

    with engine.begin() as conn:
        rows = conn.execute(
            select_stmt,
            {"ids": ids, "uid": user_id}
        ).mappings().all()

        if len(rows) != len(ids):
            raise HTTPException(
                status_code=404,
                detail="Booking not found or already cancelled"
            )

        # Calculate all refunds before changing any booking records.
        for r in rows:
            if r["depart_at"] <= now:
                raise HTTPException(
                    status_code=400,
                    detail="This flight has already departed"
                )

            refund, _ = refund_policy(
                r["total_cents"],
                r["created_at"],
                r["depart_at"],
                now
            )

            refund_items.append((r, refund))
            total_refund += refund*100

        # All selected bookings must belong to the same payment
        # if a combined Stripe refund is required.
        if total_refund > 0:
            payment_refs = {r["payment_ref"] for r in rows}

            if len(payment_refs) != 1 or not next(iter(payment_refs)):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Selected bookings must belong to the same "
                        "payment to be cancelled together. "
                        "Please cancel bookings from separate payments individually."
                    )
                )

            payment_ref = next(iter(payment_refs))

            # Stable key prevents duplicate refunds if this request is retried.
            key_data = f"{payment_ref}:{','.join(map(str, ids))}:{total_refund}"
            idempotency_key = (
                "booking-cancel-" +
                hashlib.sha256(key_data.encode()).hexdigest()
            )

            try:
                refund_response = stripe.Refund.create(
                    payment_intent=payment_ref,
                    amount=total_refund,
                    reason="requested_by_customer",
                    idempotency_key=idempotency_key
                )

                stripe_refund_id = refund_response.id
                stripe_refund_status = refund_response.status

            except stripe.StripeError:
                raise HTTPException(
                    status_code=502,
                    detail="Stripe could not process the refund. No bookings were cancelled."
                )

        # Only update the database after Stripe accepts the refund.
        for r, refund in refund_items:
            conn.execute(
                text("""
                    UPDATE passenger_seat
                    SET status = 'cancelled',
                        cancelled_at = now(),
                        refund_cents = :refund,
                        cancel_reason = 'traveler'
                    WHERE id = :id
                """),
                {
                    "refund": refund,
                    "id": r["id"],
                },
            )

            refund_emails.append({
                "recipient_email": r["email"],
                "passenger_name": r["traveler_name"],
                "booking_ref": r["booking_ref"],
                "flight_no": r["flight_no"],
                "origin": f'{r["origin_city"]} ({r["origin"]})',
                "destination": f'{r["destination_city"]} ({r["destination"]})',
                "departure_time": str(r["depart_at"]),
                "refund_cents": refund,
                "cancellation_type": "Passenger cancellation",
            })

    # Transaction has committed before sending emails.
    send_refund_emails_safely(refund_emails)

    return {
        "message": "Cancelled",
        "cancelled": len(ids),
        "refund_cents": total_refund,
        "stripe_refund_id": stripe_refund_id,
        "stripe_refund_status": stripe_refund_status,
    }

# ==============================================================
# 9. STAFF TOOLS (verify password, cancel/create flight, passenger list)
# ==============================================================

class PasswordVerificationRequest(BaseModel):
    password: str


@app.post("/employees/verify-password")
def verify_employee_password(
    request: PasswordVerificationRequest,
    staff_id: int = Depends(require_staff)
):
    with engine.connect() as conn:
        result = conn.execute(
            text("""
                SELECT password_hash
                FROM passenger
                WHERE id = :id
            """),
            {"id": staff_id}
        ).mappings().first()

    if not result:
        raise HTTPException(
            status_code=401,
            detail="Employee account not found."
        )

    password_matches = bcrypt.checkpw(
        request.password.encode("utf-8"),
        result["password_hash"].encode("utf-8")
    )

    if not password_matches:
        raise HTTPException(
            status_code=401,
            detail="Incorrect password."
        )

    return {"verified": True}


class FlightCancellationRequest(BaseModel):
    password: str



@app.post("/employees/flights/{flight_id}/cancel")

def cancel_flight(
    flight_id: int,
    request: FlightCancellationRequest,
    staff_id: int = Depends(require_admin)
):
    refund_emails = []
    stripe_refunds = {}
    total_refunded = 0

    with engine.begin() as conn:
        # Lock the flight so no new bookings can be made during cancellation.
        flight = conn.execute(
            text("""
                SELECT id, flight_no, origin, destination, depart_at,
                       status, depart_at <= now() AS departed
                FROM flight
                WHERE id = :flight_id
                FOR UPDATE
            """),
            {"flight_id": flight_id}
        ).mappings().first()

        if not flight:
            raise HTTPException(
                status_code=404,
                detail="Flight not found."
            )

        if flight["status"].lower() == "cancelled":
            raise HTTPException(
                status_code=400,
                detail="This flight is already cancelled."
            )

        if flight["departed"]:
            raise HTTPException(
                status_code=400,
                detail="This flight has already departed."
            )

        # Verify the authenticated employee's password.
        employee = conn.execute(
            text("""
                SELECT password_hash
                FROM passenger
                WHERE id = :id
            """),
            {"id": staff_id}
        ).mappings().first()

        if not employee:
            raise HTTPException(
                status_code=401,
                detail="Employee account not found."
            )

        password_matches = bcrypt.checkpw(
            request.password.encode("utf-8"),
            employee["password_hash"].encode("utf-8")
        )

        if not password_matches:
            raise HTTPException(
                status_code=401,
                detail="Incorrect password."
            )

        # Retrieve all confirmed bookings on this flight.
        passengers = conn.execute(
            text("""
                SELECT
                    ps.id,
                    ps.booking_ref,
                    ps.total_cents,
                    ps.payment_ref,
                    ps.traveler_name,
                    p.email,
                    f.flight_no,
                    f.origin,
                    f.destination,
                    f.depart_at,
                    o.city AS origin_city,
                    d.city AS destination_city
                FROM passenger_seat ps
                JOIN passenger p ON p.id = ps.passenger_id
                JOIN flight f ON f.id = ps.flight_id
                JOIN airport o ON o.code = f.origin
                JOIN airport d ON d.code = f.destination
                WHERE ps.flight_id = :flight_id
                  AND ps.status = 'confirmed'
                FOR UPDATE OF ps
            """),
            {"flight_id": flight_id}
        ).mappings().all()

        # Group booking amounts by Stripe PaymentIntent.
        # Multiple passengers can share one PaymentIntent.
        refunds_by_payment = {}

        for passenger in passengers:
            payment_ref = passenger["payment_ref"]

            if not payment_ref:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Booking {passenger['booking_ref']} "
                        "does not have a Stripe payment reference."
                    )
                )

            if payment_ref not in refunds_by_payment:
                refunds_by_payment[payment_ref] = 0

            refunds_by_payment[payment_ref] += passenger["total_cents"]

        # Issue one full refund per PaymentIntent.
        for payment_ref, refund_amount in refunds_by_payment.items():

            if refund_amount <= 0:
                continue

            # Stable idempotency key prevents duplicate refunds
            # if this operation is retried.
            key_data = f"flight-cancel:{flight_id}:{payment_ref}"

            idempotency_key = (
                "flight-cancel-" +
                hashlib.sha256(key_data.encode()).hexdigest()
            )

            try:
                refund = stripe.Refund.create(
                    payment_intent=payment_ref,
                    amount=refund_amount*100,
                    reason="requested_by_customer",
                    metadata={
                        "flight_id": str(flight_id),
                        "cancellation_type": "airline"
                    },
                    idempotency_key=idempotency_key
                )

                stripe_refunds[payment_ref] = {
                    "refund_id": refund.id,
                    "status": refund.status,
                    "amount_cents": refund_amount
                }

                total_refunded += refund_amount

            except stripe.StripeError as e:
                raise HTTPException(
                    status_code=502,
                    detail=(
                        "Stripe could not process a refund. "
                        f"Flight cancellation was not completed: {str(e)}"
                    )
                )

        # Mark all affected bookings as cancelled.
        for passenger in passengers:
            conn.execute(
                text("""
                    UPDATE passenger_seat
                    SET status = 'cancelled',
                        cancelled_at = now(),
                        refund_cents = total_cents,
                        cancel_reason = 'flight_cancelled'
                    WHERE id = :id
                """),
                {"id": passenger["id"]}
            )

        # Cancel the flight itself.
        conn.execute(
            text("""
                UPDATE flight
                SET status = 'cancelled'
                WHERE id = :flight_id
            """),
            {"flight_id": flight_id}
        )

        # Prepare refund emails.
        refund_emails = [
            {
                "recipient_email": r["email"],
                "passenger_name": r["traveler_name"],
                "booking_ref": r["booking_ref"],
                "flight_no": r["flight_no"],
                "origin": f'{r["origin_city"]} ({r["origin"]})',
                "destination": f'{r["destination_city"]} ({r["destination"]})',
                "departure_time": str(r["depart_at"]),
                "refund_cents": r["total_cents"],
                "cancellation_type": "Airline cancellation",
            }
            for r in passengers
            if r["email"]
        ]

    # Database transaction has committed.
    emails_failed = 0

    for email_data in refund_emails:
        try:
            send_refund_email(**email_data)
        except Exception as e:
            emails_failed += 1
            print(
                f"Failed to send refund email to "
                f"{email_data['recipient_email']}: {e}"
            )

    emails_sent = len(refund_emails) - emails_failed

    return {
        "message": "Flight successfully cancelled.",
        "flight_id": flight_id,
        "status": "cancelled",
        "bookings_refunded": len(passengers),
        "total_refunded_cents": total_refunded,
        "stripe_refunds": list(stripe_refunds.values()),
        "emails_sent": emails_sent,
        "emails_failed": emails_failed
    }


def send_refund_email(
    recipient_email: str,
    passenger_name: str,
    booking_ref: str,
    flight_no: str,
    origin: str,
    destination: str,
    departure_time: str,
    refund_cents: int,
    cancellation_type: str,
):
    smtp_email = os.getenv("SMTP_EMAIL")
    smtp_password = os.getenv("SMTP_PASSWORD")

    if not smtp_email or not smtp_password:
        raise ValueError("SMTP email credentials are not configured.")

    refund_amount = f"${refund_cents:.2f}"

    message = EmailMessage()
    message["Subject"] = f"Refund Confirmation - Flight {flight_no}"
    message["From"] = f"Flight Reservation System <{smtp_email}>"
    message["To"] = recipient_email

    message.set_content(f"""
Hello {passenger_name},

Your flight booking has been cancelled successfully.

Booking Details:
Booking Reference: {booking_ref}
Flight Number: {flight_no}
Origin: {origin}
Destination: {destination}
Scheduled Departure: {departure_time}

Refund Details:
Refund Amount: {refund_amount}
Cancellation Type: {cancellation_type}

Your refund has been recorded in our reservation system.

Thank you for using the Flight Reservation System.

Flight Reservation System
""")

    with smtplib.SMTP("smtp.gmail.com", 587) as server:
        server.starttls()
        server.login(smtp_email, smtp_password)
        server.send_message(message)


def send_refund_emails_safely(refunds: list[dict]):
    """Send emails without undoing cancellations if SMTP fails."""
    for refund in refunds:
        try:
            send_refund_email(**refund)
        except Exception as e:
            print(
                f"Failed to send refund email to "
                f"{refund.get('recipient_email')}: {e}"
            )

def generate_flight_number(conn):
    while True:
        flight_no = f"FH{random.randint(0, 999):03d}"

        existing = conn.execute(
            text("""
                SELECT 1
                FROM flight
                WHERE flight_no = :flight_no
            """),
            {"flight_no": flight_no},
        ).first()

        if existing is None:
            return flight_no
        
class FlightCreate(BaseModel):
    plane_id: int
    origin: str = Field(min_length=3, max_length=3)
    destination: str = Field(min_length=3, max_length=3)
    depart_at: datetime
    duration_minutes: int = Field(gt=0, le=24 * 60)

class FlightUpdate(BaseModel):
    plane_id: int | None = None
    depart_at: datetime | None = None
    duration_minutes: int | None = Field(default=None, gt=0, le=1440)


@app.put("/employees/flights/{flight_id}")
def update_flight(
    flight_id: int,
    body: FlightUpdate,
    staff_id: int = Depends(require_staff),
):
    if body.plane_id is None and body.depart_at is None and body.duration_minutes is None:
        raise HTTPException(
            status_code=400,
            detail="Provide a departure time, duration, or aircraft to update"
        )

    with engine.begin() as conn:
        flight = conn.execute(
            text("""
                SELECT id, plane_id, origin, depart_at, arrive_at, status
                FROM flight
                WHERE id = :id
                FOR UPDATE
            """),
            {"id": flight_id},
        ).mappings().first()

        if not flight:
            raise HTTPException(status_code=404, detail="Flight not found")

        if flight["status"] != "scheduled":
            raise HTTPException(
                status_code=400,
                detail="Only scheduled flights can be edited"
            )

        if flight["depart_at"] <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=400,
                detail="A flight that has already departed cannot be edited"
            )

        new_plane_id = body.plane_id or flight["plane_id"]

        # Changing aircraft can invalidate existing seat assignments.
        if new_plane_id != flight["plane_id"]:
            confirmed = conn.execute(
                text("""
                    SELECT COUNT(*)
                    FROM passenger_seat
                    WHERE flight_id = :id
                      AND status = 'confirmed'
                """),
                {"id": flight_id},
            ).scalar_one()

            if confirmed:
                raise HTTPException(
                    status_code=409,
                    detail="Aircraft cannot be changed while confirmed bookings exist"
                )

            plane_exists = conn.execute(
                text("SELECT 1 FROM plane WHERE id = :id"),
                {"id": new_plane_id},
            ).first()

            if not plane_exists:
                raise HTTPException(status_code=400, detail="Aircraft does not exist")

        duration = body.duration_minutes
        if duration is None:
            duration = int(
                (flight["arrive_at"] - flight["depart_at"]).total_seconds() / 60
            )

        new_depart = body.depart_at or flight["depart_at"]

        if new_depart.tzinfo is None:
            timezone_name = conn.execute(
                text("SELECT timezone FROM airport WHERE code = :origin"),
                {"origin": flight["origin"]},
            ).scalar_one()

            new_depart = new_depart.replace(tzinfo=ZoneInfo(timezone_name))

        if new_depart <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=400,
                detail="Departure time must be in the future"
            )

        new_arrive = new_depart + timedelta(minutes=duration)

        conn.execute(
            text("""
                UPDATE flight
                SET plane_id = :plane_id,
                    depart_at = :depart_at,
                    arrive_at = :arrive_at
                WHERE id = :id
            """),
            {
                "plane_id": new_plane_id,
                "depart_at": new_depart,
                "arrive_at": new_arrive,
                "id": flight_id,
            },
        )

    return {
        "message": "Flight updated successfully",
        "flight_id": flight_id,
        "plane_id": new_plane_id,
        "depart_at": new_depart,
        "arrive_at": new_arrive,
    }


@app.post("/flights", status_code=201)
def create_flight(body: FlightCreate, staff_id: int = Depends(require_staff)):
    origin = body.origin.upper()
    destination = body.destination.upper()

    if origin == destination:
        raise HTTPException(
            status_code=400,
            detail="Origin and destination must be different"
        )

    try:
        with engine.begin() as conn:
            zones = {
                r["code"]: r["timezone"]
                for r in conn.execute(
                    text("""
                        SELECT code, timezone
                        FROM airport
                        WHERE code IN (:o, :d)
                    """),
                    {"o": origin, "d": destination},
                ).mappings()
            }

            if origin not in zones or destination not in zones:
                raise HTTPException(
                    status_code=400,
                    detail="Unknown origin or destination airport"
                )

            # Interpret the departure time as local time at the origin.
            depart = body.depart_at

            if depart.tzinfo is None:
                depart = depart.replace(tzinfo=ZoneInfo(zones[origin]))

            if depart <= datetime.now(timezone.utc):
                raise HTTPException(
                    status_code=400,
                    detail="Departure time must be in the future"
                )

            # Calculate arrival using elapsed flight duration.
            arrive = depart + timedelta(minutes=body.duration_minutes)
            flight_no = generate_flight_number(conn)

            row = conn.execute(
                text("""
                    INSERT INTO flight (
                        flight_no,
                        plane_id,
                        origin,
                        destination,
                        depart_at,
                        arrive_at
                    )
                    VALUES (
                        :flight_no,
                        :plane_id,
                        :origin,
                        :destination,
                        :depart_at,
                        :arrive_at
                    )
                    RETURNING id, flight_no, plane_id, origin, destination,
                              depart_at, arrive_at, status,
                              premium_fare_cents, standard_fare_cents,
                              economy_fare_cents
                """),
                {
                    "flight_no": flight_no,
                    "plane_id": body.plane_id,
                    "origin": origin,
                    "destination": destination,
                    "depart_at": depart,
                    "arrive_at": arrive,
                },
            ).mappings().first()

    except IntegrityError as e:
        sqlstate = getattr(e.orig, "sqlstate", None)

        if sqlstate == "23503":
            raise HTTPException(status_code=400, detail="Plane does not exist")

        if sqlstate == "23505":
            raise HTTPException(
                status_code=409,
                detail="A flight with this number and departure time already exists",
            )

        raise

    return {
        "message": "Flight created",
        "flight": dict(row)
    }


FLIGHT_HEADER_SQL = """
SELECT id, flight_no, status, origin, destination, depart_at, arrive_at
FROM flight
WHERE id = :flight_id
"""


MANIFEST_SQL = """
SELECT ps.id AS booking_id, ps.booking_ref, ps.traveler_name, ps.status,
       ps.checked_bags, ps.checked_in_at,
       s.seat_no, s.tier,
       p.id AS passenger_id, p.email AS account_email, p.full_name AS account_name
FROM passenger_seat ps
JOIN seat s      ON s.id = ps.seat_id
JOIN passenger p ON p.id = ps.passenger_id
WHERE ps.flight_id = :flight_id
  AND (ps.status = 'confirmed' OR CAST(:include_cancelled AS boolean))
ORDER BY length(s.seat_no), s.seat_no
"""



@app.get("/flights/{flight_id}/passengers")
def get_flight_passengers(
    flight_id: int,
    include_cancelled: bool = False,
    staff_id: int = Depends(require_staff),
):
    with engine.connect() as conn:
        flight = conn.execute(text(FLIGHT_HEADER_SQL), {"flight_id": flight_id}).mappings().first()
        if not flight:
            raise HTTPException(status_code=404, detail="Flight not found")
        rows = conn.execute(
            text(MANIFEST_SQL),
            {"flight_id": flight_id, "include_cancelled": include_cancelled},
        ).mappings().all()

    return {
        "flight": {
            "id": flight["id"],
            "flight_no": flight["flight_no"],
            "status": flight["status"],
            "from_code": flight["origin"],
            "to_code": flight["destination"],
            "depart_at": flight["depart_at"],
            "arrive_at": flight["arrive_at"],
        },
        "passenger_count": sum(1 for r in rows if r["status"] == "confirmed"),
        "passengers": [
            {
                "booking_id": r["booking_id"],
                "booking_ref": r["booking_ref"],
                "traveler_name": r["traveler_name"],
                "seat_no": r["seat_no"],
                "tier": r["tier"],
                "booked_by": {
                    "passenger_id": r["passenger_id"],
                    "name": r["account_name"],
                    "email": r["account_email"],
                },
            }
            for r in rows
        ],
    }


# ==============================================================
# 10. REPORTS (popular routes, frequent cities, Excel export)
# ==============================================================

# REP-2: routes ranked by confirmed bookings MADE in the period (booking date),
# with the revenue those bookings brought in.
POPULAR_ROUTES_SQL = """
SELECT f.origin, o.city AS origin_city, f.destination, d.city AS dest_city,
       COUNT(ps.id) AS bookings, SUM(ps.total_cents) AS revenue_cents
FROM passenger_seat ps
JOIN flight f  ON f.id = ps.flight_id
JOIN airport o ON o.code = f.origin
JOIN airport d ON d.code = f.destination
WHERE ps.status = 'confirmed'
  AND ps.created_at::date BETWEEN :start AND :end
GROUP BY f.origin, o.city, f.destination, d.city
ORDER BY bookings DESC, revenue_cents DESC, f.origin, f.destination
LIMIT :limit
"""

# REP-3: cities ranked by scheduled flights departing from or arriving at them,
# for flights DEPARTING in the period (local date at the origin airport).
# UNION ALL stacks "one row per departure" on top of "one row per arrival",
# then GROUP BY adds them up per airport.
FREQUENT_CITIES_SQL = """
SELECT a.city, a.code,
       SUM(m.is_departure) AS departures,
       SUM(m.is_arrival)   AS arrivals,
       COUNT(*)            AS total_flights
FROM (
    SELECT f.origin AS code, 1 AS is_departure, 0 AS is_arrival
    FROM flight f JOIN airport o ON o.code = f.origin
    WHERE f.status = 'scheduled'
      AND (f.depart_at AT TIME ZONE o.timezone)::date BETWEEN :start AND :end
    UNION ALL
    SELECT f.destination AS code, 0 AS is_departure, 1 AS is_arrival
    FROM flight f JOIN airport o ON o.code = f.origin
    WHERE f.status = 'scheduled'
      AND (f.depart_at AT TIME ZONE o.timezone)::date BETWEEN :start AND :end
) m
JOIN airport a ON a.code = m.code
GROUP BY a.city, a.code
ORDER BY total_flights DESC, departures DESC, a.city
LIMIT :limit
"""

REPORT_DEFAULT_DAYS = 90       # default period: 90 days back to 90 days ahead
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def report_period(start: date | None, end: date | None) -> tuple[date, date]:
    today = date.today()
    start = start or today - timedelta(days=REPORT_DEFAULT_DAYS)
    end = end or today + timedelta(days=REPORT_DEFAULT_DAYS)
    if start > end:
        raise HTTPException(status_code=400, detail="start must be on or before end")
    return start, end


def build_xlsx(title: str, start: date, end: date, columns: list[tuple[str, str]], rows: list[dict]):
    """One-sheet workbook: title, period, bold header, one row per ranked item.
    columns = [(header, key)]; keys ending in _cents are written as dollars."""
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]                    # Excel sheet names max 31 chars

    width = len(columns) + 1                 # +1 for the Rank column
    ws.append([title])
    ws.append([f"Period: {start.isoformat()} to {end.isoformat()}"])
    ws.append([])
    ws.append(["Rank"] + [h for h, _ in columns])
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=width)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=width)
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"].font = Font(italic=True, color="555555")

    header_fill = PatternFill("solid", fgColor="F2EDFC")
    for cell in ws[4]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    for rank, row in enumerate(rows, start=1):
        values = [rank]
        for _, key in columns:
            v = row[key]
            values.append(v / 100 if key.endswith("_cents") and v is not None else v)
        ws.append(values)
        for col, (_, key) in enumerate(columns, start=2):
            if key.endswith("_cents"):
                ws.cell(row=ws.max_row, column=col).number_format = '"$"#,##0.00'

    # Column widths: fit the longest value (min 8, max 40 characters)
    for col in range(1, width + 1):
        letter = get_column_letter(col)
        longest = max(len(str(c.value)) for c in ws[letter][3:] if c.value is not None)
        ws.column_dimensions[letter].width = min(max(longest + 3, 8), 40)
    ws.freeze_panes = "A5"                   # header stays visible while scrolling

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def report_response(slug: str, title: str, start: date, end: date,
                    columns: list[tuple[str, str]], rows: list[dict], fmt: str):
    if fmt == "xlsx":
        filename = f"{slug}_{start.isoformat()}_{end.isoformat()}.xlsx"
        return StreamingResponse(
            build_xlsx(title, start, end, columns, rows),
            media_type=XLSX_MEDIA_TYPE,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return {
        "report": slug,
        "start": start,
        "end": end,
        "rows": [{"rank": i, **r} for i, r in enumerate(rows, start=1)],
    }


@app.get("/reports/popular-routes")
def popular_routes_report(
    start: Annotated[date | None, BlankIsNone] = None,
    end: Annotated[date | None, BlankIsNone] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
    format: Literal["json", "xlsx"] = "json",
    staff_id: int = Depends(require_admin),   # AUTH-3: admins only
):
    start, end = report_period(start, end)
    with engine.connect() as conn:
        rows = conn.execute(
            text(POPULAR_ROUTES_SQL), {"start": start, "end": end, "limit": limit}
        ).mappings().all()
    rows = [
        {
            "origin": r["origin"], "origin_city": r["origin_city"],
            "destination": r["destination"], "dest_city": r["dest_city"],
            "bookings": r["bookings"], "revenue_cents": int(r["revenue_cents"]),
        }
        for r in rows
    ]
    columns = [
        ("From", "origin"), ("From city", "origin_city"),
        ("To", "destination"), ("To city", "dest_city"),
        ("Confirmed bookings", "bookings"), ("Revenue", "revenue_cents"),
    ]
    return report_response("popular-routes", "Most Popular Routes", start, end, columns, rows, format)


@app.get("/reports/frequent-cities")
def frequent_cities_report(
    start: Annotated[date | None, BlankIsNone] = None,
    end: Annotated[date | None, BlankIsNone] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
    format: Literal["json", "xlsx"] = "json",
    staff_id: int = Depends(require_admin),   # AUTH-3: admins only
):
    start, end = report_period(start, end)
    with engine.connect() as conn:
        rows = conn.execute(
            text(FREQUENT_CITIES_SQL), {"start": start, "end": end, "limit": limit}
        ).mappings().all()
    rows = [
        {
            "city": r["city"], "code": r["code"],
            "departures": r["departures"], "arrivals": r["arrivals"],
            "total_flights": r["total_flights"],
        }
        for r in rows
    ]
    columns = [
        ("City", "city"), ("Airport", "code"),
        ("Departures", "departures"), ("Arrivals", "arrivals"), ("Total flights", "total_flights"),
    ]
    return report_response("frequent-cities", "Most Frequently Flown Cities", start, end, columns, rows, format)
