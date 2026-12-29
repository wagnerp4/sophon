# Code map

`sophon-cli map` shows where a codebase is large, complex and changed often. It reads the project and its git history, and writes nothing except the file you name with `--svg`. Nothing leaves the machine and no model is asked.

```text
sophon-cli map [FOLDER] [--since DATE] [--limit N] [--json] [--svg FILE]
sophon-cli map [FOLDER] --folders [--change SOURCE] [--limit N] [--json]
sophon-cli map [FOLDER] --improve [--since DATE] [--limit N] [--json]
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

## Folders

`sophon-cli map --folders` shows which folders use which. It lists what lies in one folder, the parts that are built on the others first, and then the uses that go against the way of most others. Those close a circle: none of the folders in it can be understood or changed alone. With `--change changes`, `branch` or `pr:12` it names the uses against the way that the change adds, anywhere in the project.

- **Which folder.** The one you name. At the top of a checkout Sophon goes down as long as one folder holds 80% of the files, so it shows what lies in `src` and not `src` itself. Name a folder in it to see further down.
- **A use** is a function, class or file that uses a function, class or constant of another file, as described [below](#what-a-change-can-break). It belongs to the folder where the two paths part: `src/cli/chat.py` using `src/backend/hf/load.py` is `cli -> backend` in `src`. Files that lie in the folder itself are one row, `(files here)`.
- **Against the way.** Folders that use each other, directly or through others, are lined up so that few uses go backwards; those that do are listed, each with an example. Whether one is a mistake is for you to judge: a base class beside the folders that use it can be fine.
- **New.** A use between two folders is new when no other use went that way before. When a change brings a circle, the uses that close it are named. Files that only move or get another name keep the circles they were in, unless they take one to another folder that was already there. When one file is split into several, its old circles can be named as new. When folders become one, uses that were there can close a circle; then the weakest is named.
- **Left out:** tests, other languages, uses that are not sure, and imports of a name that the file does not use itself, so a circle of such imports is not seen. Files that cannot be parsed are named, because uses in them are missing. When the project is too large to be read in time, no use is called new, and Sophon says so.
- `--json` prints everything: `units` with their `layer` from the top, `arrows` with `count`, `against`, `new` and up to five `places` (file, who, file it uses, what), and `new_against` for the whole project.

## What to improve

`sophon-cli map --improve` names what is hard to change, in the folder you name and those inside it. All of it is counted from the code and the git history. These are places to look at, not mistakes: a long list of simple cases can be fine as it is.

- **Complicated functions** have a complexity of 16 or more, counted as in [Inside a file](#inside-a-file). A class or the code outside functions is named when a function deeper in it is that complicated. Those whose file changes often come first: they are sorted by the commits of the file times the square root of the complexity. At most three of one file are named, with how many more there are in it.
- **Large files** have 1,000 lines or more, in any language that the map reads. Those that change often come first here too.
- **Uses against the way of the others** are those that `--folders` lists, from all folders at once. Those with few places come first, because they are the easiest to turn around. Uses between a folder and the files right beside it are left out: a package often keeps its shared types and what puts its parts together there.
- Tests are left out. Functions and uses are Python only, and files that cannot be parsed are named. At most 200 of each kind are kept; Sophon says when there is more or when the time was over.
- `--json` prints `functions`, `files` and `uses`, with all numbers and up to five places for each use.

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

## A change block by block

`sophon-cli review [changes | branch | pr 12] --steps` cuts a change into blocks and lists them in the order to look at them. With `--patch` each block shows its changed lines.

- **A block** is a Python function, or what a class or a file has outside its functions. A deleted class is one block with its methods. Files in other languages, tests, deleted files and Python files that cannot be split are one block each. Every changed line that is not empty stands in exactly one block.
- **Order.** Code comes first, then tests, then documents and data. The blocks of a file stay together, and the file with the riskiest block comes first. Riskiest is what the change removes although something still uses it, then what most places use, tests left out, then what is most complex.
- **Users and tests** are found as described [above](#what-a-change-can-break), with the same gaps, and include code that the change touches too.
- At most 2,000 blocks are listed. When the time runs out, the rest is shown as whole files, and Sophon says so.

The picture in the [README](../../README.md) comes from this command, run in the Sophon folder:

```bash
uv run sophon-cli map src --since 2026-06-01 --svg data/assets/code-map.svg
```
