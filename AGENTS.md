# AGENTS.md

Guidelines for AI agents working in this repository.

## Project

Web app for car detailing businesses and their clients.
- Owners publish availability and manage appointments.
- Clients book appointments in free slots at detailing facilities.

## Tech stack

- **Backend:** Python only (use a `backend/` directory). Azure Functions (Python), Azure Table Storage, Pydantic, pytest.
- Hosting is Microsoft Azure; see `DESIGN.md` for the full design, which is the source of truth.
- **Frontend:** JavaScript only (use a `frontend/` directory). No TypeScript. Prefer React (Vite) with plain `.js`/`.jsx` files.
- Do not introduce other backend languages or frameworks (Node/Express, etc.) for server logic.

## Terminal rules

- **Never** run inline Python via `python -c ...` (or `python - <<EOF`, piped code, etc.). It corrupts the user's terminal.
- To run Python code, write it to a `.py` file (script or test) and run `python path\to\file.py` or `pytest`.
- Use the project virtual environment at `.venv`.
- Shell is Windows PowerShell 5.1: chain with `;`, not `&&`.
- Add dependencies to `backend/requirements.txt` (Python) or `frontend/package.json` (JS) rather than ad-hoc installs.

## Code conventions

- Python: PEP 8, type hints, small modules (routers / models / schemas / services).
- JavaScript: ES modules, functional components, `const`/`let` only.
- Keep secrets out of the repo; use environment variables and a `.env.example`.
- Write tests for booking logic (overlapping slots, availability, cancellations).
- Keep changes minimal and focused; don't output unrequested large rewrites.

