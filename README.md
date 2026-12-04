# Quizly Backend

Django REST API for the Developer Akademie Quizly project. Users can register,
sign in, generate quizzes from YouTube videos, list their own quizzes, and view,
edit or delete them. Quiz generation combines audio extraction, local Whisper
transcription and Gemini structured output. SQLite stores users, quizzes,
questions and authentication sessions.

Official references:

- [Quizly endpoint documentation](https://cdn.developerakademie.com/courses/Backend/EndpointDoku/index.html?name=quizly)
- [Official Quizly frontend](https://github.com/Developer-Akademie-Backendkurs/project.Quizly)

## Prerequisites

The verified development environment is Windows 10, VS Code and PowerShell with
Python **3.13.17**, pip **26.2.2**, Git **2.53.0.windows.1**, Node.js **22.22.3**,
and FFmpeg/FFprobe **9.1**. These are tested development versions, not mandatory
minimum versions. Use Python 3.13 for the documented setup; a project-wide
minimum Python version has not been verified. The pinned yt-dlp version requires
Node.js **22.0.0 or newer** for its configured Node runtime. No minimum Git or
FFmpeg version has been established here.

Install Python 3.13 with the Windows `py` launcher, Git and Node.js, and make
their executables available on `PATH`.
Node.js is used by yt-dlp for YouTube extraction; the frontend has no Node build
step. Internet access is needed for dependencies, YouTube, the initial Whisper
model download and Gemini. Allow disk space and memory for Whisper and its
PyTorch dependencies; transcription runs on the CPU.

### Install FFmpeg globally (required)

1. Download a Windows build via [FFmpeg downloads](https://ffmpeg.org/download.html).
2. Extract it to a permanent location, for example `C:\Tools\ffmpeg`.
3. In Windows **Environment Variables**, add the directory containing both
   `ffmpeg.exe` and `ffprobe.exe` (for example `C:\Tools\ffmpeg\bin`) to `Path`.
   This must be an installation outside the virtual environment.
4. Restart PowerShell and VS Code so they inherit the updated `PATH`.

Verify in a new PowerShell window:

```powershell
py -3.13 --version
py -3.13 -m pip --version
git --version
node --version
where.exe ffmpeg
where.exe ffprobe
ffmpeg -version
ffprobe -version
```

Both FFmpeg tools must be discoverable by the terminal running Django. Installing
a Python package named FFmpeg does not install these system executables.

## Backend setup

Run the following commands in PowerShell:

```powershell
git clone https://github.com/zohrehhabibidev/Quizly-Project.git
cd Quizly-Project
py -3.13 --version
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python --version
python -m pip --version
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

If PowerShell blocks activation, replace `python` in every subsequent Python
command with `.\.venv\Scripts\python.exe`, including version checks, dependency
installation, secret generation, migrations, Django checks, superuser creation,
startup and tests. For example, use
`.\.venv\Scripts\python.exe -m pip install -r requirements.txt` and
`.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000`.

The direct dependencies pinned in `requirements.txt` are:

| Dependency | Version | Purpose |
| --- | --- | --- |
| Django | 5.2.19 | Web framework, ORM and Admin |
| djangorestframework | 3.17.2 | REST API and serialization |
| djangorestframework-simplejwt | 5.5.1 | JWTs and token blacklist |
| django-cors-headers | 4.9.0 | Credentialed frontend requests |
| python-dotenv | 1.2.4 | Load root `.env` |
| yt-dlp[default] | 2026.11.23 | YouTube audio extraction |
| openai-whisper | 20250625 | Local speech transcription |
| google-genai | 3.6.1 | Gemini API client |

### Configure `.env`

Generate a new Django secret locally:

```powershell
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

Paste the result into `SECRET_KEY` in `.env`, enclosed in double quotes. Obtain
your own Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).
Edit the copied file for local HTTP evaluation:

```dotenv
SECRET_KEY="paste-your-generated-secret-here"
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
CORS_ALLOWED_ORIGINS=http://127.0.0.1:5500

GEMINI_API_KEY="paste-your-own-api-key-here"
GEMINI_MODEL=gemini-3.5-flash-lite
```

`GEMINI_MODEL` above is the value supplied by `.env.example`. The configured
model must be available to your API key and support structured JSON output;
model access and quota depend on your Google account. There is no automatic
model fallback. Keep `.env` private; never commit or share keys.

For local HTTP, change the example's `DEBUG=False` to `DEBUG=True`: the backend
sets Secure authentication cookies when debug is disabled. `DEBUG=True` is for
local development only. Use HTTPS and `DEBUG=False` for deployment.

`ALLOWED_HOSTS` contains hostnames without schemes or ports.
`CORS_ALLOWED_ORIGINS` contains exact frontend origins, including scheme and
port, without a trailing slash; multiple values are comma-separated. Existing
process environment variables take precedence over `.env`. Restart Django after
configuration changes.

### Initialize and start Django

From the backend root with the virtual environment active:

```powershell
python manage.py migrate
python manage.py check
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:8000
```

Migrations create `db.sqlite3` locally, including the JWT blacklist tables.
The API base URL is `http://127.0.0.1:8000/api/`. No homepage is configured at `/`.

Open `http://127.0.0.1:8000/admin/` and log in with the superuser credentials.
Quizzes and questions are registered in Admin; the custom user model currently
has no Admin registration. Admin uses Django session authentication separately
from API JWT cookies. Local `DEBUG=True` also enables development static-file
serving for the Admin interface.

Quiz creation dates (`created_at`) can be edited in Admin to evaluate the
frontend's **Today** and **Last 7 Days** grouping.

## Connect the unchanged official frontend

Keep the frontend in a separate sibling directory. In a second terminal, from
the directory containing the backend clone:

```powershell
git clone https://github.com/Developer-Akademie-Backendkurs/project.Quizly.git Quizly-Frontend
cd Quizly-Frontend
```

Open that folder in VS Code and serve `index.html` with the **Live Server**
extension at `http://127.0.0.1:5500`. Keep Django running in its own terminal.
The supplied frontend targets `http://127.0.0.1:8000/api/`; no frontend changes,
`npm install` or build command are needed. Do not open it using `file://`.

Use `127.0.0.1` consistently for both servers. If Live Server chooses another
port, add that exact origin to backend `CORS_ALLOWED_ORIGINS` and restart Django.
Register through the frontend, log in, then submit an accessible YouTube video
with spoken content to generate a quiz. Open it from the library to take the
quiz or edit its title and description.

## AI generation pipeline

1. Validate `https://www.youtube.com/watch?v={id}` (also `youtube.com` and
   `m.youtube.com`) or `https://youtu.be/{id}` and normalize the 11-character
   video ID. Shorts and embed URL formats are not supported.
2. Download one video's audio with yt-dlp and convert it to WAV using FFmpeg.
3. Transcribe it locally with the multilingual Whisper `base` model on CPU.
   The model is downloaded on first use and cached; language is auto-detected.
4. Send the transcript to Gemini and validate its structured JSON: a title,
   description and exactly ten questions, each with four distinct options and
   one answer matching an option.
5. Save the quiz and questions atomically for the authenticated owner. Temporary
   audio is cleaned up; failed creation does not leave a partial quiz.

Generation is synchronous, so the first request and longer videos can take
time. Transcripts are sent to Google's Gemini service; transcripts exceeding
100,000 characters are rejected before the Gemini request.

## REST API and authentication

All paths below are relative to `/api/` and require their trailing slash.

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `register/` | Register with `username`, `email`, `password`, `confirmed_password` |
| POST | `login/` | Log in with `username`, `password`; set JWT cookies |
| POST | `token/refresh/` | Renew access using the refresh cookie |
| POST | `logout/` | Revoke the current session and clear cookies |
| GET | `quizzes/` | List the authenticated user's quizzes |
| POST | `quizzes/` | Generate a quiz from JSON `{"url":"https://www.youtube.com/watch?v=VIDEO_ID"}` |
| GET | `quizzes/{id}/` | Retrieve an owned quiz and its questions |
| PATCH | `quizzes/{id}/` | Update its `title` and/or `description` |
| DELETE | `quizzes/{id}/` | Delete an owned quiz and its questions |

Login sets `access_token` and `refresh_token` as HttpOnly cookies with
`SameSite=Lax`. Access tokens have a maximum lifetime of five minutes, capped by
the remaining refresh-session lifetime. Refresh sessions last one day. Refresh
issues a new access cookie without rotating the refresh token or extending the
session. Logout revokes the session, including its access tokens. Protected
endpoints read the access cookie. Tokens are not
returned for storage in JavaScript or accepted through a Bearer header.

Login and authenticated browser requests must include credentials; the official
frontend already does this. Registration does not require authentication cookies.
Every unsafe API request (including registration and login) must supply
an allowed `Origin` or trusted `Referer`. For Postman or CLI evaluation, preserve
cookies and explicitly send `Origin: http://127.0.0.1:5500`. Registration does
not log the user in automatically.

## Automated tests

With dependencies installed and `.env` configured, run from the backend root:

```powershell
python manage.py test
```

For a focused generation-pipeline run:

```powershell
python manage.py test quiz_app.tests.test_pipeline
```

Django creates a separate test database. External download, transcription and
Gemini boundaries are mocked in the corresponding automated tests; passing
them does not establish live service availability or frontend acceptance.

## Troubleshooting and limitations

- **Missing FFmpeg, FFprobe or Node:** verify the commands above in the same
  terminal that starts Django, then restart VS Code after changing `PATH`.
- **Login does not persist / CORS or origin 403:** use the documented hosts and
  ports, `DEBUG=True` for local HTTP, the exact allowed frontend origin, and
  credentialed requests. Do not mix `localhost` and `127.0.0.1`.
- **Configuration or database errors:** fill `SECRET_KEY`, check inherited
  environment variables, activate `.venv`, and run migrations before startup.
- **Quiz generation returns 500:** verify video accessibility, spoken content,
  network access, Whisper model availability, Gemini key/model access and quota.
  The API deliberately returns the generic `Quiz generation failed.` message.
  YouTube restrictions, provider changes and invalid AI output can prevent
  generation even with a valid URL.
- **Slow generation:** CPU transcription and external calls run within the
  request; there is no background job queue or progress endpoint. Whisper
  transcription is serialized within each process.
- Quiz answers are included in API responses for frontend quiz evaluation.
  Quiz attempts and scores are not persisted by this backend. The Django
  development server instructions above are for local evaluation.

### Legal Information

This repository contains only the Quizly backend. The official frontend provided by Developer Akademie is used without modifications. Legal pages, including the imprint and privacy policy, are outside the scope of this backend implementation. Before any public deployment, the operator must review and update the applicable legal information.
