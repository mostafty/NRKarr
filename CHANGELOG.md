# Changelog

All notable changes to NRKarr. Versions follow [Semantic Versioning](https://semver.org): `MAJOR.MINOR.PATCH`.

## [1.0.0] – 2026-11-30

First public release.

### Added
- Follow NRK TV series and films: add them by link or search, and new episodes are downloaded as soon as NRK publishes them, with NRK's Norwegian subtitles.
- Stable file names: episodes with a temporary NRK title ("Fredag", "I dag") are named by air date, and renamed automatically once NRK settles the title.
- Optional spring/autumn season numbering (like TVDB) for weekly shows, with a preview before files are moved.
- AI subtitle translation into about 50 languages with Claude (Anthropic) or free OpenRouter models. Choose Norwegian + translation in one subtitle, or translation only. Switching style later needs no new AI requests.
- Jellyfin support: rescans after downloads and translations, posters and artwork for missing pictures, and a one-click fix for shows Jellyfin matched to the wrong programme.
- Welcome tour on first start: folders, translation, AI service and key, languages and subtitle style, Jellyfin.
- Docker image and `docker-compose.yml` for Windows, macOS and Linux (Intel/AMD and ARM).
- Version number shown in the sidebar.
