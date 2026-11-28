# Python Stepper for Zed

**Point your agent to [AGENTS.md](AGENTS.md) to set up Python Stepper in Zed.** If you're new to Python, copy this into Codex or Claude Code on your Mac:

> Set up Python Stepper for Zed on my Mac. Follow https://github.com/ContactTrusted/zed-python-stepper/blob/main/AGENTS.md and get the project files if needed. Keep my existing Zed settings and shortcuts. Test it with the playlist example, then tell me which keys to press to run my own Python file, step forward, and go back.

Prefer to install it yourself? Jump to [manual setup](#use-it-in-zed).

A Python teaching tool for Zed that lets you move forward and backward through a recorded run and see when each variable changes.

Zed is the best IDE. When I started learning Python in it, though, I opened the debugger and had no idea what to click. When I was learning Java, the IDE I used made it easy to follow a program one line at a time. Seeing the values change helped me understand what the code was doing. In Zed I kept wanting to go back one step and ask, “Wait, what was that variable before this line ran?”

I built this so I could keep learning in Zed and see my code the way it made sense to me. If you've ever stared at a loop and wished you could watch the same two lines again, I hope it helps you too.

You can also run a Python file normally with **⌘R**, or open a separate Memory terminal beside your program's input and output.

## Try a lesson

From the root of this repository on macOS, run:

```sh
python3 step_lesson.py examples/playlist.py
```

Press **Enter** to advance. In the example, the second time the pointer reaches `total += seconds`, Memory shows `total = 42` and `seconds = 18`. Advance once and `total` becomes `60`. Press **B** to see the previous values again. The full playlist prints `85`.

## Use it in Zed

The integration uses Zed's built-in tasks and runs locally. You'll need Zed and Python 3.9 or later with the standard-library `curses` module. The supplied shortcuts are for macOS.

1. From this repository, copy the three runtime files into the directory used by the tasks:

   ```sh
   mkdir -p "$HOME/.local/share/zed-python-stepper"
   cp zed_python.py step_lesson.py step_companion.py "$HOME/.local/share/zed-python-stepper/"
   ```

2. In Zed's command palette, open **zed: open tasks** and **zed: open keymap file**. Merge the entries from [tasks.json](zed/tasks.json) and [keymap.json](zed/keymap.json) into their respective arrays. Replace any task with the same label and preserve unrelated entries. If a shortcut already runs a different task, choose which binding to keep.
3. Open a project folder you trust, then click inside a saved Python file. Press **⌘R** for ordinary output or **Control–Option–R** to start a lesson.
4. To see variables and code in a separate terminal, focus the lesson terminal, press **⌘D** to split, then press **Control–Option–M** in the spare terminal. To open it by name, press **⌘⇧P**, choose **task: spawn**, then **Step lesson memory**. Drag its tab into the split you want if necessary. Click **Step lesson** to advance or enter input.

Run and Step use the nearest `.venv` or `venv` from the file's folder up to the project root. With both names in the same folder, `.venv` wins. When there is no environment, they use the task's Python. A script's own third-party libraries belong in its environment. The helper itself uses the Python standard library.

To uninstall, remove the entries you added to Zed and the three copied Python files.

## Read the display

| In Step lesson | What happens |
| --- | --- |
| Enter or → | Advance to the next recorded step. At an input prompt, Enter submits your answer. |
| B or ← | Return to the previous recorded state. |
| R | Skip to the next input request, review boundary, or end. |
| Q | Quit the lesson. |

The `>` marks the displayed line. Variables show their values **before** that line executes. Step 0 normally has no assigned variables. Inside a function, Memory groups its parameters and local variables. In the Memory terminal, **W** wraps long source lines and **Q** closes that view.

## Execution and privacy

Use trusted scripts and virtual environments. Step runs the selected file **once**, recording ahead until an input request, a history limit, or completion. You enter input when you reach its prompt. Going back replays the recorded values. File writes and network requests in your script can already have happened by the time you view a step.

The helper runs locally without an account, API key, or network service. Interactive Step writes a temporary snapshot so a Memory terminal can attach, even when you're using just one pane. The snapshot can include the script's path, source lines, and variable values, including values derived from input. It uses a directory accessible to your OS user and deletes the session files on normal exit. A crash or forced quit can leave them on disk.

The stepper follows the selected file. Imported modules run normally. It's designed for small, sequential programs that use `input()` and `print()`. Threads, asynchronous execution and programs that take over the terminal have limited support.

## Tests

```sh
python3 -B -m unittest discover -s tests
```

The suite includes interactive terminal checks. Optional tests exercise richer Memory previews when Requests and Beautiful Soup are already installed.
