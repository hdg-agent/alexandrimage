# Changelog
All notable changes to this project are documented here, following [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]
### Added
- Demo sample (`demo/`, 120 images) and screenshots, so the explorer can be tried without generating anything.
- MIT licence for the code.
### Changed
- The hourly git checkpoint is now opt-in (`ASSETLIB_GIT_CHECKPOINT=1`) and never pushes.
- `scripts/explorer.sh` rebuilds the explorer when needed and accepts `ROOT=<dir>`.
### Fixed
- Explorer: a search typed from the home page could show an empty gallery, because infinite scroll appended to the previous view's cards and superseded the new search.
- Explorer: the image viewer now closes on back/forward navigation.

## [0.1.0] - 2026-12-04
### Added
- Cost guard (free-model whitelist, inline cost, key spend), quota scheduler, detached supervised daemon.
- Coverage taxonomy and sampler; grid slicing, background removal, seamless tiles; full-frame-only mode.
- CLIP curation, index (JSON/CSV), static catalogue, progress reports and contact sheets.
- Alexandrie explorer (Rust): rooms, justified gallery, series, word and semantic search, facets, similar images, atlas, shelf, remix workshop.
### Fixed
- Whitelist built from both `/models` listings (image models were missing from the default one).
