# Code map

`sophon-cli map` shows where a codebase is large, complex and changed often. It reads the project and its git history, and writes nothing except the file you name with `--svg`. Nothing leaves the machine and no model is asked.

```text
sophon-cli map [FOLDER] [--since DATE] [--limit N] [--json] [--svg FILE]
```

- Without options it prints the files to look at first, in 80 columns.
- `--since` sets from when on commits count, as git reads dates: `2026-06-01` or `3 months ago`. The default is 12 months. Git takes a date it cannot read as now, and then no commits count.
- `--json` prints every file: `path`, `lines`, `commits`, `complexity`, `estimated`. Beside `files` stand `name`, `since` and `cut`, which is `true` when not everything was read.
- `--svg` draws the code as a city. Folders are districts and files are blocks: the ground is the lines, the height the commits and the color the complexity. Opened in a browser, a block shows its numbers when you point at it. An existing file is replaced; a link is refused.

The app shows the same city in its [Map tab](serve.md#map), where you can turn it.

FOLDER must be in a git checkout. Without it, the current folder is used.

## What is counted

- **Files.** Code files that git knows, and new ones that it does not ignore. Links, what lies behind a linked folder, binary files and files over 2 MB are left out.
- **Commits.** How many commits since the date changed the file, without merges. Commits from before a rename stay with the old name.
- **Complexity.** 1 plus the decisions (`if`, loops, `except`, `and`/`or` and so on) in the most complex function of the file. Python files up to 300,000 characters are parsed. For larger ones, those that your Python version cannot parse, and other languages the number is estimated from keywords and marked with `~`. Do not compare the two closely.
- **Order.** The table sorts by commits times the square root of complexity.

At most 20,000 files are read, for a minute at most, and the picture draws the 3,000 largest. Both say so when there is more.

The picture in the [README](../../README.md) comes from this command, run in the Sophon folder:

```bash
uv run sophon-cli map src --since 2026-06-01 --svg data/assets/code-map.svg
```
