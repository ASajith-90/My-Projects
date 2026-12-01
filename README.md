SeatLock – Smart Event Booking System

A limited-capacity event booking application designed to manage event reservations reliably and prevent seat overbooking, even when multiple users attempt to book seats simultaneously.

🚀 Project Overview

SeatLock is a web-based event booking system built using Python Flask and database transaction management. It supports user authentication, event creation, temporary seat reservations, booking confirmation and cancellation.

The application focuses on reliable seat allocation and data consistency under concurrent booking requests.

✨ Key Features

- User registration and login
- Event creation and event listing
- Temporary seat reservation with automatic expiry
- Booking confirmation and cancellation
- Prevention of seat overbooking
- Idempotent booking confirmation
- User-specific reservation access
- Database consistency reconciliation
- Concurrent booking load testing

🛠️ Technology Stack

Component| Technology
Backend| Python, Flask
Frontend| HTML, CSS, JavaScript
Database| PostgreSQL, SQLite
Server| Gunicorn
Testing| Python
Deployment| Render

⚙️ Installation and Setup

1. Clone the repository

git clone https://github.com/ASajith-90/My-Projects.git

2. Open the project directory

cd My-Projects

3. Install dependencies

pip install -r requirements.txt

4. Run the application

python app.py

5. Open in your browser

http://localhost:8000

The application uses SQLite for local development by default.

🧪 Testing

Run the automated tests:

python tests/test_guarantees.py

Run the concurrent booking load test:

python loadtest.py http://localhost:8000 200 20

This simulates 200 users competing for 20 available seats.

🔐 Reliability and Booking Guarantees

- No Overbooking: Atomic database updates prevent available seats from becoming negative.
- Automatic Expiry: Expired reservations release their seats.
- Idempotency: Repeated confirmation requests do not create duplicate bookings.
- Authorization: Users can only confirm or cancel their own reservations.
- Reconciliation: Database availability is checked against reservation records.

☁️ Deployment

The project includes a "render.yaml" configuration for deployment using Render with PostgreSQL.

For production, configure the "DATABASE_URL" environment variable.

📁 Project Structure

My-Projects/
│
├── static/
├── tests/
├── app.py
├── loadtest.py
├── requirements.txt
├── render.yaml
├── Procfile
├── PROMPTS.md
└── README.md

👨‍💻 Developer

Sajith

GitHub: https://github.com/ASajith-90

---

Built to explore reliable backend development, database transactions, concurrency handling and event reservation systems.
