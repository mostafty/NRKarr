# NRKarr

**Like Sonarr and Radarr, but for NRK.**

Follow NRK TV series and films, download new episodes automatically, and translate their Norwegian subtitles into the languages you speak.

<p align="center">
  <img src="docs/screenshots/library.png" alt="The library" width="49%">
  <img src="docs/screenshots/add-series.png" alt="Adding a series from an NRK link" width="49%">
</p>

* **Add** a series or film by pasting an NRK TV link or searching by name.
* **Downloads** new episodes as soon as NRK publishes them, with NRK's Norwegian subtitles.
* **Translates** those subtitles with an AI into about 50 languages. Choose Norwegian + translation together (great for learning Norwegian) or translation only.
* **Keeps file names stable**, even when NRK renames an episode later, and works nicely with **Jellyfin**.

A short welcome tour sets everything up on first start.

> **For people who live in Norway.** NRK licenses most of its programmes for viewing in Norway only.
> Use NRKarr only if you live in Norway, and only for your own personal viewing. Do not use it from abroad
> (for example through a VPN) or to share NRK's programmes with others.

---

## Screenshots

**Library** – everything you follow, with episodes still waiting for a translation listed on top.

<img src="docs/screenshots/library.png" alt="The library">

**Adding a series** – paste an NRK TV link and choose which episodes to download.

<img src="docs/screenshots/add-series.png" alt="Adding a series from an NRK link">

**Searching NRK** – or find a series or film by name.

<img src="docs/screenshots/search.png" alt="Searching NRK by name">

**A series** – every episode, whether it is on disk, and which subtitle languages it has.

<img src="docs/screenshots/series.png" alt="A series page with episodes and subtitle languages">

**Settings** – translation languages, subtitle style and Jellyfin.

<img src="docs/screenshots/settings.png" alt="Settings for translation and Jellyfin">

**On a phone** – the same app on a small screen.

<p align="center"><img src="docs/screenshots/mobile.png" alt="The library on a phone" width="300"></p>

**Welcome tour** – folders, AI service, languages and subtitle style on first start.

<p align="center">
  <img src="docs/screenshots/welcome.png" alt="Welcome tour" width="32%">
  <img src="docs/screenshots/ai-service.png" alt="Choosing Claude or free models for translation" width="32%">
  <img src="docs/screenshots/languages-and-style.png" alt="Languages and the two subtitle styles" width="32%">
</p>

---

## Install with Docker (Windows, macOS, Linux)

### 1. Install Docker

| Your computer | Install |
|---|---|
| Windows 10/11 | [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/) |
| macOS (Intel or Apple Silicon) | [Docker Desktop for Mac](https://docs.docker.com/desktop/setup/install/mac-install/) |
| Linux | [Docker Engine](https://docs.docker.com/engine/install/) (includes `docker compose`) |
| Synology / Unraid / other NAS | Use the NAS's Docker or Container app with the same `docker-compose.yml` |

Start Docker Desktop once after installing it, so it is running.

### 2. Download NRKarr

Open a terminal (Windows: **PowerShell**) and run:

```bash
git clone https://github.com/mostafty/NRKarr.git
cd NRKarr
```

No git? Download the ZIP from the GitHub page (**Code → Download ZIP**), unpack it, and open a terminal in that folder.

### 3. Choose where your library lives

Copy the example settings file:

```bash
cp .env.example .env
```

(Windows PowerShell: `copy .env.example .env`)

Open `.env` in any text editor and set `MEDIA_DIR` to the folder for your NRK library. NRKarr creates `Shows`, `Movies` and `.staging` inside it.

```ini
MEDIA_DIR=/Users/you/NRK          # macOS
MEDIA_DIR=/home/you/NRK           # Linux
MEDIA_DIR=C:/Users/you/NRK        # Windows – use forward slashes
```

If you leave it as it is, the library goes into a `media` folder next to the app.

On **Linux**, also set `PUID` and `PGID` to your user's IDs (run `id -u` and `id -g`), so the downloaded files belong to you.

### 4. Start it

```bash
docker compose up -d
```

The first start builds the app and takes a few minutes. Then open **http://localhost:8899** in your browser. From another device on your network, use `http://<this-computer's-IP>:8899`.

The welcome tour asks for:
- your folders (already filled in correctly for Docker);
- whether you want translation, and your AI key;
- your languages and subtitle style;
- your Jellyfin address and key, if you use Jellyfin.

### Everyday commands

| What | Command |
|---|---|
| Stop | `docker compose down` |
| Start again | `docker compose up -d` |
| See the log | `docker compose logs -f` |
| Update to the newest version | `git pull` then `docker compose up -d --build` |

Your settings, database and API keys are kept in the `data` folder next to `docker-compose.yml`, and your videos are in `MEDIA_DIR`. Both survive updates and restarts.

### Jellyfin

* Jellyfin on the **same computer**: in the tour, use `http://host.docker.internal:8096`. Inside Docker, `localhost` means the container itself.
* Point Jellyfin's TV library at `MEDIA_DIR/Shows` and its film library at `MEDIA_DIR/Movies`.

---

## Install without Docker

You need **Python 3.12+** and **ffmpeg**:
- macOS: `brew install python ffmpeg`
- Debian/Ubuntu: `sudo apt install python3 python3-venv ffmpeg`
- Windows: install Python from python.org and ffmpeg from ffmpeg.org, and add both to `PATH`.

```bash
git clone https://github.com/mostafty/NRKarr.git
cd NRKarr
python3 -m venv venv
venv/bin/pip install -r requirements.txt          # Windows: venv\Scripts\pip install -r requirements.txt
venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8899
```

Then open http://localhost:8899. Settings are stored in the `data` folder.

---

## Translation

Subtitles are translated by an AI. Only the subtitle text is sent, never the video. You choose the service in the welcome tour or under **Settings**:

* **Claude (Anthropic)**, recommended. Claude Haiku gives the best translations and is fast. It costs about 1–2 US cents per episode, paid in advance on [platform.claude.com](https://platform.claude.com/settings/keys); $5 covers roughly 300 episodes.
* **Free models (OpenRouter)**. No cost, but a limited number of requests per day, slower, and the quality varies. Get a key at [openrouter.ai/keys](https://openrouter.ai/keys).

For each language, the subtitle is saved next to the episode:
- `Episode.no-en.srt`: Norwegian with the translation underneath;
- `Episode.en.srt`: translation only.

Every player (Jellyfin, Plex, VLC, Infuse …) can show them.

---

## Security

NRKarr has **no login**. Anyone who can open the page can use it and change its settings. Run it on your home network only, and do not forward its port to the internet. If you need remote access, use a VPN (for example Tailscale or WireGuard).

---

## Who may use it

NRKarr is made for people who **live in Norway**, to watch NRK programmes they are already allowed to watch on tv.nrk.no, in their own way and with subtitles in their own language.

* NRK holds the rights to most programmes **for Norway only**, which is why tv.nrk.no blocks them abroad. NRKarr does not try to get around that, and must not be used to do so (no VPNs or proxies from outside Norway).
* Downloads are for **your own household's personal viewing**. Do not share, upload or sell them.
* NRKarr is an independent hobby project. It is not made, endorsed or supported by NRK.

---

## License

NRKarr is free software under the [GNU General Public License v3.0](LICENSE), the same license as [nrkdownload](https://github.com/marhoy/nrk-download), which it uses for downloading.

---

## For developers

* [docs/CODE_WALKTHROUGH.md](docs/CODE_WALKTHROUGH.md) explains every file and function.
* Every push to `main` and every version tag (`v1.2.0`) builds a Docker image for Intel/AMD and ARM, and publishes it to `ghcr.io/mostafty/nrkarr`.
