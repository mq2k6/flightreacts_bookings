<div align="center">

# ✈️ FlightReacts Bookings

**Search flights, book seats, pay with Stripe, and manage it all from one place.**

![React](https://img.shields.io/badge/React_19-20232A?style=flat-square&logo=react&logoColor=61DAFB)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white)
![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white)
![Vite](https://img.shields.io/badge/Vite-646CFF?style=flat-square&logo=vite&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL_16-4169E1?style=flat-square&logo=postgresql&logoColor=white)
![Stripe](https://img.shields.io/badge/Stripe-635BFF?style=flat-square&logo=stripe&logoColor=white)

</div>

---

## Contents

- [Features](#features)
- [Tech stack](#tech-stack)
- [Project layout](#project-layout)
- [Getting started](#getting-started)
- [Running the tests](#running-the-tests)
- [Adding screens from Figma](#adding-screens-from-figma)

## Features

| For travelers | For staff |
|---|---|
| Sign up and log in | Separate employee login, with admin and staff roles |
| Search one-way and round-trip flights with filters | Create, edit and cancel flights |
| Book seats and pay by card through Stripe | Automatic full refunds and email notices when a flight is cancelled |
| See and cancel bookings from the account page | Passenger list for every flight |
| | Popular-route and frequent-city reports, exportable to Excel |

## Tech stack

| Layer | Technology | Where |
|---|---|---|
| Frontend | React + TypeScript + Tailwind CSS, built with Vite | `src/frontend/` |
| Backend | FastAPI (Python) | `src/backend/main.py` |
| Database | PostgreSQL | `sprint1_initial_schema.sql`, `db/` |
| Payments | Stripe | backend + `Confirm_Booking.tsx` |

## Project layout

```
flightreacts_bookings/
├── sprint1_initial_schema.sql   # base database schema
├── db/
│   ├── migrations/              # sprint 2 and 3 migrations (re-runnable)
│   └── seed/                    # test data + cleanup script
├── src/
│   ├── package.json             # run npm from here
│   ├── backend/main.py          # the whole API
│   └── frontend/
│       ├── pages/               # one file per screen
│       ├── components/          # shared pieces (flight cards, Stripe checkout)
│       └── utils/
├── tests/                       # API acceptance tests (pytest)
├── requirements.txt             # all Python dependencies
└── test.bat                     # Windows: start backend + frontend together
```

## Getting started

### Prerequisites

- **Python 3.13+**
- **Node.js 20+**
- **PostgreSQL 16** (local install, Docker, or a hosted database)
- A **Stripe** account in test mode, for the API keys

### 1. Install dependencies

```bash
pip install -r requirements.txt
cd src && npm install
```

### 2. Create the database

```bash
createdb flightreacts
psql -d flightreacts -f sprint1_initial_schema.sql
psql -d flightreacts -f db/migrations/sprint2_migration.sql
psql -d flightreacts -f db/migrations/sprint3_migration.sql
```

> [!TIP]
> Migrations are re-runnable, so running one twice is harmless.

### 3. Load test data *(optional)*

```bash
psql -d flightreacts -f db/seed/seed_test_data.sql
```

Every test account ends in `@example.com` and uses the password `TestPass123!`.
To reseed, run `db/seed/cleanup_test_data.sql` first.

### 4. Configure environment variables

Both `.env` files are git-ignored. **Never commit them.**

**`src/backend/.env`**

```ini
DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/flightreacts
JWT_SECRET=any-long-random-string
STRIPE_SECRET_KEY=sk_test_...

# Optional: needed only to email passengers when a flight is cancelled
SMTP_EMAIL=you@gmail.com
SMTP_PASSWORD=your-app-password
```

> [!IMPORTANT]
> Keep the `postgresql+psycopg://` prefix on `DATABASE_URL`. The backend won't start without
> `DATABASE_URL`, `JWT_SECRET` and `STRIPE_SECRET_KEY`.

**`src/.env`**

```ini
VITE_STRIPE_PUBLISHABLE_KEY=pk_test_...
```

### 5. Run the app

Start the backend and the frontend in two terminals:

```bash
# Terminal 1: API on http://localhost:8000
cd src/backend
uvicorn main:app --reload
```

```bash
# Terminal 2: app on http://localhost:5173
cd src
npm run dev
```

> [!NOTE]
> On Windows, `test.bat` opens both in separate windows. It expects a virtual environment at `.venv/`.

Open **http://localhost:5173** in your browser. The backend only accepts requests from that address.

## Running the tests

The `tests/` folder holds `pytest` acceptance tests that call the running backend, one test per user story.
They create and delete real data, so **always run them against a local test database, never the team database.**

See [`tests/README.md`](tests/README.md) for the full walkthrough.

## Adding screens from Figma

Screens exported with Figroot need some cleanup before they fit in:

1. **Add the file** to `src/frontend/pages/` (a full screen) or `src/frontend/components/` (a reusable piece), e.g. `SearchFlights.tsx`.
2. **Fix the name** if it starts with a number: `1LogInSignUp` → `LogInSignUp`.
3. **Remove the Next.js-only setup** Figroot suggests (`next/font`, `tailwind.config.ts`). The `font-inter` class already works here.
4. **Wire it up.** Turn placeholder text into real `<input>`s, make buttons and links do something, and add a route in `src/frontend/App.tsx`.
