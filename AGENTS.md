# Helping someone set up Python Stepper for Zed

Use the [README setup instructions](README.md#use-it-in-zed) and the shipped [tasks](zed/tasks.json) and [shortcuts](zed/keymap.json). Start with the defaults. Adapt a path or shortcut when the user's setup calls for it.

## Install alongside existing settings

- On macOS, check the Python available to Zed's terminal with `python3 --version` and `python3 -c "import curses"`. The helper requires Python 3.9 or later. The supplied configuration and release checks target macOS.
- Keep the three Python files together in the directory named by the tasks. If the user wants another install location, update all three task commands and keep the helper paths quoted.
- Merge only the relevant entries into the user's active Zed tasks and keymap files. Preserve existing tasks, bindings and comments. If a proposed shortcut is already in use, use Zed's task picker for the first check and let the user choose which binding to keep.
- Keep task labels and their keymap `task_name` values in sync, including the literal `Run $ZED_FILENAME`. Run and Step take the saved file from Zed's editor context.

## Check the setup

Open this repository as a trusted workspace and focus [examples/playlist.py](examples/playlist.py). Ordinary Run should print `85`. Start Step lesson, split the terminal and open Step lesson memory. Advance in Step lesson to the second visit to `total += seconds`. Memory should show `total = 42` and `seconds = 18`. Enter should show `60`, and Back should restore `42`.

- **The task picker works but the shortcut doesn't.** Check which pane has focus and whether another binding uses that shortcut. Run and Step expect a focused, saved Python file.
- **A lesson cannot import a package.** Check which project folder is open and which environment the launcher will select. It checks the nearest marked `.venv` or `venv` from the file toward the workspace root. Use that environment to check the lesson's dependencies.
- **The two views appear as tabs together.** Drag the Memory tab into the spare terminal split. Enter input and step in the Step lesson terminal.

For command-line verification, use the README demo and test command. Report which paths and shortcuts were configured, what actually ran, and whether focus and pane placement were observed in Zed.
