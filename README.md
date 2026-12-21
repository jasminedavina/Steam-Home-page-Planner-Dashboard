# 🎮 Steam Home-Page Planner

An interactive dashboard that answers one question for a Steam promotions
manager: **which games should we feature on the home-page banner next month?**

Built with **Python**, **Pandas / NumPy**, **SQLite** and **Plotly Dash** for the
2026 PDDS (Programming for Data-Driven Systems) final project.

## Setup

Requires **Python 3.10+**.

```bash
cd dashboard
pip install -r requirements.txt
```

## Run

```bash
python make_db.py      # builds steam.db (run once, or to rebuild the data)
python app.py          # starts the dashboard
```

Then open <http://127.0.0.1:8054> in your browser. Stop the server with `Ctrl+C`.

## Optional: real game cover art

Game thumbnails load from Steam's CDN. Newer titles use image URLs that can't be
guessed from the game ID, so run this once to look them up and cache them (a
placeholder tile is shown for anything not cached):

```bash
python fetch_artwork.py
```
