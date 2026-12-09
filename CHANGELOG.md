# Changelog

## Unreleased

### Changed

- **`texi doctor` reports the source grammars.** A new "Source grammars" section shows whether the LaTeX and BibTeX grammars are cached, and fetches missing ones. A missing grammar does not make doctor fail, because scans fall back to a simpler method.
- **Grammar downloads time out.** A download stops after 120 seconds in `texi init`, `texi sync` and `texi doctor`, and after 20 seconds when a scan needs a grammar that was never fetched. A stalled network no longer hangs texi.
- **Smaller grammar cache.** texi deletes the 27 MB grammar archive once both grammars are extracted, because they load from the extracted files.

### Fixed

- **`texi doctor` outside a project.** With no `.texenv/` and no TeX Live on your PATH, `texi doctor` listed every tool as missing. It now says there is nothing to check and suggests `texi init`. In a folder with `texproject.toml` but no `.texenv/`, it suggests `texi sync`. It still exits with code 1.
- **`texi doctor` lists each broken tool once.** Broken tools were shown in the tools box and then again below it. The note that `texi build` installs latexmk now only appears inside a project.
- **`texi pdf-fonts outline` could lose glyphs.** When two glyph names in a Type 3 font stood for the same character, such as `A` and `A_` or `A` and `uni0041`, the converted font drew one glyph in both places. The converted fonts now map each character code straight to its glyph. Glyph names, `/Encoding` and `/ToUnicode` are unchanged, so copying text from the PDF still works.
- **More messages that could crash on markup.** Three more messages joined separately escaped text: `--debug` command output, the Type 3 font warning, and the `texi diff` error for a missing main file. Command output that contained something like `[/` and `]` could make them fail with a `MarkupError`. A test now checks every message for this.

## 1.3.0 — 2026-12-08

### Changed

- **tree-sitter-language-pack 2.** texi now uses version 2.1 of the grammar pack. With 2.x installed, texi 1.2.1 stopped at startup with `ImportError: cannot import name 'get_parser'`.
- **The BibTeX grammar is fetched up front.** `texi init` and `texi sync` now download the BibTeX grammar along with the LaTeX one, with a spinner while each downloads. `texi build` can then explain bibtex and biber errors offline. Both grammars are kept in `~/.cache/texi/grammar`.
- **Old grammar caches are removed.** The pack keeps each of its versions in a separate directory of about 30 MB. Once both grammars are on disk, texi deletes the directories of other versions.
- **Dependencies have upper bounds.** Each dependency is capped below its next major version, or its next minor version while it is still at 0.x, so a breaking release is no longer installed automatically.

### Fixed

- **Package fields that look like markup.** `texi cache info` crashed with a `MarkupError` when a package's field name and value together formed a Rich tag, such as `x[/` and `]`. The same could happen in 11 other messages that combine paths, error text or names. Each message is now escaped as a whole.
- **`.bib` hints without the BibTeX grammar.** When the grammar was not downloaded and there was no network, `texi build` stopped with an error. It now leaves the bibtex and biber errors without hints.

## 1.2.1 — 2026-12-04

### Changed

- **`texi doctor` checks everything texi runs.** It runs `kpsewhich`, the engine, `updmap`, `fmtutil`, `latexmk` and biber, and shows one line per tool. In a standalone `.texenv/` it also checks that each tool comes from the tree, and names the package to install when one is missing (for example, `updmap-sys` comes from `texlive-scripts`). It no longer stops at the first missing tool.
- **`texi doctor` compiles a test document.** This finds a missing or outdated format, and the "Mismatched LaTeX support files" error that appears when `expl3` and the format come from different LaTeX releases. `texi formats` fixes both.
- **`texi doctor` exits with code 1 when something is broken**, so you can use it in scripts and CI. Paths inside your project are shown relative, such as `.texenv/bin/...`.

### Fixed

- `texi formats`, `texi updmap` and `texi luaotfload` print an error instead of a traceback when the tool is not installed.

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
