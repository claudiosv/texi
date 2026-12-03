# Build, preview, diff, clean

## `texi build`

Compile the project to PDF with latexmk, using the settings in `texproject.toml`. texi pipes a `.latexmkrc` generated from the config to `latexmk` on every run. texi parses latexmk's log output and prints a pretty summary of errors, warnings and overfull boxes. It also intelligently guesses the line numbers for warnings and errors.

| option | description |
|---|---|
| `--strict` | Stop at the first error instead of pressing on to produce a PDF. |
| `--full` | Rebuild everything, even if latexmk thinks nothing changed (`go_mode = "full-rebuild"`). |
| `--silent`, `-s` | Reduce output to errors and the final status. |
| `--diagnostics` | Show latexmk's internal decisions (very verbose). |
| `--raw` | Show latexmk's full output instead of a cleaned-up summary. |
| `--guess-lines` | Estimate a line (marked `~`) for warnings that TeX gives none. |
| `--rm-pdf` | Delete the old PDF first, so a failed build leaves none behind. |
| `--debug` | Show every external command texi runs, along with its output. |

After a successful build or preview, texi warns if the PDF contains Type 3 fonts (disable with `build.check_type3 = false`). See [PDF fonts](pdf-fonts.md).

### Build output

`texi build` hides latexmk's output behind a progress line and, when it finishes, prints what matters from the TeX and biber/bibtex logs: errors with `file:line` and the offending source, warnings (undefined references, missing characters, ...) de-duplicated, and a count of over/underfull boxes. A missing package (`File 'x.sty' not found`) comes with a `texi add x` hint. If a build fails without a parseable error, the tail of latexmk's output is shown.

`--guess-lines` fills in a line (shown as `~12`) for warnings that TeX gives none, using the last line seen earlier in the same file, so treat it as "at or after". `--raw` prints latexmk's complete output instead.

File names for warnings come from tracking `(file` / `)` in the log, which is a heuristic: it can be off when a package prints unbalanced parentheses.

## `texi preview`

Build, open the PDF viewer, and rebuild automatically whenever you save (`latexmk -pvc`). Press Ctrl-C to stop. It takes the same options as `texi build` and prints the same summary after every rebuild, followed by "Watching for changes".

On macOS, if Skim is installed and `build.pdf_previewer` is unset, texi uses Skim. See the viewer keys in the [configuration](../configuration.md#viewers).

## `texi diff`

Compile a PDF that marks the changes between two versions of the document with [latexdiff](https://www.ctan.org/pkg/latexdiff). No git needed: the versions are files or folders.

```bash
texi diff ../submitted/                  # an older copy of the project against this one
texi diff ~/Downloads/paper-v1.tex       # an older main file (its \input files beside it) against this project
texi diff v1/ v2/                        # two copies of the project
texi diff --type=CHANGEBAR ../submitted/ # changebars in the margin instead of colours
```

`OLD` is a `.tex` file or a folder. A folder is either a copy of the project, with the main file under its `src_dir`, or a flat folder with the main file at the top. `NEW` is a project folder and defaults to the current project. Both are compiled with the current project's `texproject.toml` and `.texenv/`. Options texi doesn't know go to latexdiff; write them as `--option=value`.

texi flattens each version's main file with `latexpand`, runs `latexdiff` on the two and builds the result in a temporary copy of `NEW`. The copy leaves out `.texenv/`, `.git` and the build folders. Nothing in your project changes except the diff PDF.

latexdiff and latexpand are installed into `.texenv/` the first time, as are packages the markup needs (`ulem`, `changebar`, ...).

The PDF goes to `<out_dir>/<jobname>-diff.pdf` (e.g. `build/main-diff.pdf`) and opens in the viewer, as `texi preview` does.

| option | description |
|---|---|
| `--main FILE` | Main `.tex` file, relative to `src_dir`. Default: the only file in `targets`. |
| `--output`, `-o PATH` | Write the PDF here instead. The viewer then stays closed unless `--view` is given. |
| `--view` / `--no-view` | Open the PDF when done, or don't. |
| `--keep-tmp` | Keep the temporary copies (printed at the end) for debugging. |
| `--strict`, `--silent`, `--raw` | As for `texi build`. |
| `--debug` | Show every external command texi runs. |

## `texi git-diff`

Like `texi diff`, but the two versions are git revisions. It works like `git latexdiff` and takes the same options as `texi diff`.

```bash
texi git-diff HEAD^                    # previous commit against the latest one
texi git-diff HEAD --                  # latest commit against the working tree (also: -- HEAD)
texi git-diff main HEAD                # branch main against the latest commit
texi git-diff --type=CHANGEBAR HEAD^   # changebars in the margin instead of colours
```

`OLD` alone compares with `HEAD`. texi exports the revisions with `git archive`, so the index and working tree are untouched. The working-tree side includes untracked files that aren't ignored. Submodules are not exported.

## `texi clean`

Delete generated build files (`latexmk -c`). The PDF stays, and the `clean_ext` extensions are removed.

| option | description |
|---|---|
| `--all` | Also delete the PDF and other final outputs (`latexmk -C`). |
| `--debug` | Show every external command texi runs. |
