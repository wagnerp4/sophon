# Code map

`sophon-cli map` shows where a codebase is large, complex and changed often. It reads the project and its git history, and writes nothing except the file you name with `--svg`. Nothing leaves the machine and no model is asked.

```text
sophon-cli map [FOLDER] [--since DATE] [--limit N] [--json] [--svg FILE]
sophon-cli map FILE.py [--change SOURCE] [--limit N] [--json]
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

## Inside a file

`sophon-cli map src/app.py` lists the functions of a Python file: where each one starts, its lines, its complexity, and how many places in the project use it. What a class or the file holds outside its functions has a row of its own. Functions inside functions and classes inside classes count for what is around them.

- **Users** are the functions and files that use it, in this file or another one, and what a file runs outside its functions counts once; **tests** are those in test files. `none` means that no test leads to it, directly or through other functions, as far as the code shows; it is left out when not all code could be followed, such as when a test file (`test_*.py` or `*_test.py`) cannot be parsed, which is then named, and for code outside functions, which an import alone runs. They are found as described [below](#what-a-change-can-break), with the same gaps.
- **Order.** The most used first, then the most complex.
- `--change changes`, `branch` or `pr:12` shows the file as it is after that change, without a checkout. A file that only the change has can be named too. New and changed functions come first with a `*`, and removed ones are named at the end. A changed comment inside a function counts, empty lines do not.
- `--json` prints everything, also who uses what inside the file.

Other languages are not supported yet. After 50 seconds Sophon stops and says so.

## What a change can break

`sophon-cli review [changes | branch | pr 12] --uses` lists what uses the Python functions, classes and constants that a change touches, so that you know where to look beyond the diff.

- **How.** Sophon parses the project's Python files, without running them, and follows names across files. The files on disk may be from before or after the change, so a pull request needs no checkout: Sophon puts each changed file together as it was and as it will be, and compares the two. Files where neither side fits are named. After 50 seconds it stops and says so.
- **uses / may use.** `may use` marks a method called on an object whose class the text does not show. It is counted when only one class of the project has a method of that name, or when the file imports the class. It also marks a name that can come from more than one place, such as an import with a fallback.
- **Removed or renamed** functions and files are named with whoever still uses or imports them after the change.
- **No test leads to it** means that no test uses the changed code, directly or through other functions, as far as the code shows. Tests in the same change count. It is left out when not all code was read or a test file cannot be parsed.
- **Moved code** is followed when the old file still imports it. A method that a class loses while the class moves to another file is not noticed.
- **Not seen:** other languages, files that Python cannot parse, names put together at run time, and many calls through objects. An empty list does not mean that nothing breaks.

The picture in the [README](../../README.md) comes from this command, run in the Sophon folder:

```bash
uv run sophon-cli map src --since 2026-06-01 --svg data/assets/code-map.svg
```
