# TechInfini Gemini Chatbot

A website chat assistant for TechInfini Solutions, powered by Google's Gemini API. It answers questions about the company, collects appointment bookings inside the chat, saves them to a local database, and shows them on an appointments page.

It runs as a web app (a chat widget in the bottom-right corner) and also as a terminal chat.

## Features

- **Chat widget:** starts as a small button in the bottom-right corner and opens into a larger panel. Conversation history is kept while the page is open, and a **New chat** button resets it.
- **Answers about TechInfini only:** replies are based on `techinfini_info.md` (services, hiring, industries, solutions, case studies, company, blog, contact details). Off-topic questions are politely declined.
- **Formatted replies:** bold key terms, headings, bullet lists, and underlined phone numbers, emails and links.
- **Multiple models with automatic fallback:** list several Gemini models in `.env`. If one fails, the next is tried and the user sees no raw error.
- **Friendly errors:** if every model fails, the chat shows a normal message: "Something went wrong. Please try later."
- **Appointment booking in the chat:** the assistant asks for full name, email, phone, address, preferred date and time, and an optional reason, shows a summary, and saves it only after the user confirms.
- **Validation:** the server checks every booking (valid email and phone, future date, and so on) and blocks duplicate bookings, whatever the model sends.
- **Appointments page:** view, search and filter bookings, change their status, and download them as CSV.

## Requirements

- Python 3.9 or later
- A Google Gemini API key
- A Gemini model that supports **tool (function) calling**, which booking needs
- Python packages: `flask`, `python-dotenv` and `google-genai` (listed in `requirements.txt`)

## Installation

1. Clone or download this project.

2. Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

3. Install the dependencies:

```bash
pip install -r requirements.txt
```

4. Create a `.env` file in the project directory:

```dotenv
GEMINI_API_KEY=your_api_key_here
GEMINI_MODEL=gemini-2.5-flash,gemini-2.5-flash-lite
```

### Configuration

| Variable | Required | Description |
|---|---|---|
| `GEMINI_API_KEY` | Yes | Your Gemini API key. |
| `GEMINI_MODEL` | No | One model, or an ordered, comma-separated list. The first is tried first, and the next ones are used if it fails. Defaults to `gemini-2.5-flash`. Use real model IDs such as `gemini-2.5-flash`. |
| `TIMEZONE` | No | Time zone used to understand "today" and "tomorrow" when booking. Defaults to `Asia/Kolkata`. |
| `APPOINTMENTS_DB` | No | Path of the SQLite file. Defaults to `appointments.db` next to the code. |

On Windows, if the time zone is not recognised, run `pip install tzdata`. Without it, the app falls back to India time.

## Run the Web App

```bash
python app.py
```

Open the local URL shown in the terminal (usually http://127.0.0.1:5000).

- **Chat:** `/`
- **Appointments page:** `/admin/appointments` (also reachable from the **Appointments** button in the bottom-left corner of the demo page)

The database file `appointments.db` is created automatically the first time the app starts.


## How Booking Works

1. The user says they want to book an appointment.
2. The assistant explains that it will save their details, then asks one question at a time.
3. It reads the details back and asks the user to confirm.
4. After a clear yes, Gemini calls the `list_appointments` tool in `chat.py`, which validates the data and saves it through `database.py`.
5. The assistant gives the booking reference number and says the team will be in touch.

Each booking has a status (**New**, **Contacted**, **Done** or **Cancelled**) that you change on the appointments page.

## Appointments Page

- Bookings are listed newest first, with counts per status at the top.
- Search by name, email, phone, reason or reference number.
- Change a booking's status with the dropdown on its row.
- **Download CSV** exports what is currently shown (the active search and filter).
- It works on phones, where each booking becomes a card.

## Project Files

| File | Purpose |
|---|---|
| `app.py` | Flask web server: serves the page and the chat API. |
| `chat.py` | All chatbot logic: models and fallback, system instruction, booking tool. Also the terminal chat. |
| `database.py` | SQLite storage for appointments, validation, search and status changes. |
| `admin.py` | Routes for the appointments page and its CSV download. |
| `admin.html` | The appointments page. |
| `index.html` | The demo page with the chat widget. |
| `techinfini_info.md` | Company knowledge the assistant answers from. |
| `static/bg.png` | Demo page background image (must be inside the `static` folder). |
| `requirements.txt` | Python dependencies. |
| `.env` | Local API key and settings (not committed to version control). |
| `appointments.db` | Created automatically. Contains customer data (not committed). |

## Updating the Company Knowledge

`techinfini_info.md` is a one-time snapshot of techinfini.in. To change what the assistant knows, edit that file and restart the app.

## Using the Chat on Your Own Site

`index.html` is a demo page. The **Appointments** button and the background image are for the demo only. They are marked `DEMO ONLY` in the code and can be removed when you add the chat widget to your own site.

## Troubleshooting

- **Background image does not show:** `bg.png` must be inside a folder named `static` (`static/bg.png`), and `index.html` must refer to `/static/bg.png`.
- **"Something went wrong. Please try later.":** the real error is shown in the terminal where the app is running. Check the API key and the model names in `.env`.
- **Bookings are not saved:** make sure the model supports tool calling, and check the terminal for errors.
- **Conversations disappear when the server restarts:** chats are kept in memory. Saved appointments are not affected.

## Security

- Keep your API key private. Do not add `.env` or your API key to GitHub or share them in screenshots or logs.
- `appointments.db` holds names, emails, phone numbers and addresses. Add it to `.gitignore`, do not share it, and back it up carefully.
- **The appointments page has no login.** Anyone who can reach the server can view and change bookings and download the CSV. Use it only on your own machine or a private network until authentication is added. Do not publish it on the internet as it is.