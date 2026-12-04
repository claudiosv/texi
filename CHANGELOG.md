# Changelog

## 1.2.0 — 2026-12-04

### New

- **Language packages from babel options.** `texi init`, `texi scan` and `texi unused` now read the language options of `\usepackage[..]{babel}`, and of `\documentclass[..]` when babel is loaded. They add the matching TeX Live packages, so `\usepackage[ngerman]{babel}` brings in `babel-german` and `hyphen-german`. Options that are not languages, such as `12pt` or `a4paper`, are ignored.
- **`texi doctor` checks biber.** It runs `biber --version` and shows the biber and biblatex versions side by side. It warns when biblatex is installed without biber, and when biber is installed but does not run.

### Fixed

- **biber on macOS.** With Xcode 27, the universal biber binary from TeX Live stopped before it started and printed `lipo` usage text instead. texi now installs only your Mac's architecture of biber, which runs without Xcode tools. A biber installed by an earlier texi is fixed on the next `texi sync`.
- **Package index downloads are retried.** A failed download of the TeX Live package index used to fall straight back to the cached copy, often because one mirror behind `mirror.ctan.org` was down. texi now tries 4 times, picking up another mirror each time, and says why when it still has to use the cache.
- **Checksum errors after an offline sync.** When the cached package index was older than a package on the mirrors, `texi sync` failed with "sha512 mismatch" and blamed the mirrors. It now fetches a current index and retries those packages. If that is not possible, the message names the cached index and its date instead of suggesting you pin a mirror.
- **Clearer sync output.** A download that failed no longer shows "done". When a tool such as `updmap-sys` is missing from `.texenv/`, texi says once which package did not install and what was skipped, instead of two vague lines.
- **Repeated build errors** now show how often they occurred (`(x3)`), as warnings already did.
