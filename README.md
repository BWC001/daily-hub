# daily-hub

Serverless personal Morning Briefing & Movie Watchlist dashboard built for GitHub Pages (mobile-first dark mode for iPad mini 6 & Samsung phones).

## Features
- **Morning Briefing (`index.html`)**: Smart Running Alarm (Bang Phli Open-Meteo rain & PM 2.5), Sleep & Caffeine Window calculator, Smart Commute Alert (Toll vs. No-Toll + Google Maps link), and interactive `localStorage` Top 3 Priorities.
- **Movie Watchlist Picker (`watchlist.html`)**: Mood & duration filters, random unwatched movie picker, `localStorage` watched toggles, and quick movie creation.
- **Automated Daily Updates (`.github/workflows/update.yml`)**: Runs `update_briefing.py` daily at 05:00 ICT (`0 22 * * *` UTC) and commits updated `data.json` to `main`.

## Optional GitHub Actions Secrets & Variables
- **Secrets**: `GOOGLE_MAPS_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
- **Variables**: `COMMUTE_ORIGIN`, `COMMUTE_DESTINATION`, `COMMUTE_ARRIVE_BY`
