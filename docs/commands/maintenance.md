# TeX Live maintenance

Commands that act on the TeX Live install itself.

## `texi doctor`

Check that the TeX tools texi runs are there and work, and that LaTeX's format loads. Exits 1 if something texi needs is broken, so you can use it in scripts and CI.

- **Tools:** `kpsewhich`, the engine, `updmap` and `fmtutil`, and `latexmk`. Each one is run with `--version`. In a standalone `.texenv/` they must come from the tree; a missing one is named with the package that provides it (for example, `updmap-sys` comes from `texlive-scripts`), and `texi sync` installs it. In a usertree the `-user` variants are checked, otherwise the `-sys` ones. A missing `latexmk` is only a warning, as `texi build` installs it.
- **Format:** compiles a small document that loads `expl3`. This catches a missing or outdated format, and the "Mismatched LaTeX support files" error you get when `expl3.sty` and the format come from different LaTeX releases; `texi formats` rebuilds them. It also warns when several copies of the format are visible, as a stale user format may shadow the system one.
- **biber:** runs `biber --version` and shows the biber and biblatex versions side by side. A biber that does not run fails the check when biblatex is installed; a missing biber is a warning.

| option | description |
|---|---|
| `--engine <str>` | Engine to check: `pdflatex` (default), `lualatex` or `xelatex`. |

## `texi formats`

Rebuild LaTeX format files (`fmtutil`). Offers to fix TeX Live permissions if sudo would be needed.

| option | description |
|---|---|
| `--user` | Rebuild user formats (`fmtutil-user`). |
| `--missing` | Only build formats that don't exist yet. |
| `--yes`, `-y` | Don't ask; use sudo if the TeX Live tree isn't writable. |

## `texi updmap`

Rebuild font maps (`updmap`). Run this after installing fonts.

| option | description |
|---|---|
| `--user` | Regenerate user font maps (`updmap-user`). |
| `--yes`, `-y` | Don't ask; use sudo if the TeX Live tree isn't writable. |

## `texi mktexlsr`

Rebuild TeX's file-name databases (`ls-R`) with texi's own implementation (the `mktexlsr` program is not used). Without arguments it indexes the search-path trees of `.texenv/`: `texmf-dist`, `texmf-var` and `texmf-local`. texi also does this itself after every install.

| argument | description |
|---|---|
| `DIR...` | Index these directories instead. |

## `texi luaotfload`

Rebuild the LuaTeX font database, for example when `lualatex` can't find a font.

| option | description |
|---|---|
| `--force` | Rebuild the whole database (`--update --force`). |
