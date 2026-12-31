# Agent X

Type what you want, and a local AI model does it on Windows: it opens apps, clicks, types, uses websites and runs PowerShell commands. Everything runs on your own computer.

**You stay in control.** The model picks one step at a time, and you decide how much it may do by itself:

| Mode | What happens |
|---|---|
| **Ask me** (the start) | It asks before every step |
| **Auto** | It does normal steps by itself and asks before risky ones, such as sending, deleting, installing, or commands that change something |

`Ctrl+Alt+Q` stops everything at once. While the model uses the screen, its edge glows, and a ring shows where the next click goes.

This is a student project. Small models make mistakes, and no list of risky steps is complete, so read a question before you say yes, and stay at the computer in Auto.

## Start

You need Windows 11, [Python](https://www.python.org/downloads/) 3.11 or newer, and a local model: a GGUF model file, or one in [Ollama](https://ollama.com) or [LM Studio](https://lmstudio.ai).

1. Download this repository (green **Code** button, then **Download ZIP**) and unzip it.
2. Run `Setup.bat` once.
3. Run `Agent X Open.bat`.
4. A chat bar appears at the bottom of the screen. Open its settings and choose your model: Ollama, LM Studio or a model file.

Models that follow instructions well, of about 4B and up, work best. Set the context length to 8192 or more.

Things to try: *what is my ip address*, *open wikipedia and search for the moon*, *open paint and choose red*, *close it*.

`GUIDE.txt` explains more, including what it never does and what stays private.

## How it works

1. **Look:** it reads the window in front through Windows UI Automation, the same list of buttons, boxes and texts that screen readers use. A model that understands images can also ask for a picture of that window. Pictures are never saved.
2. **Think:** the model gets the request, that list and what was done so far, and answers with one step, such as `press`, `type`, `key`, `open` or `command`. It can only choose items that are really there.
3. **Ask:** you approve the step, or Auto does if it isn't risky.
4. **Do:** the app does it, looks again and tells the model what changed. Up to 25 steps.

| File | What it does |
|---|---|
| `agentx_open/bar.py`, `bar.html` | The window: a chat bar at the bottom of the screen |
| `agentx_open/overlay.py` | The light at the edge of the screen while it works, and the ring where it will click |
| `agentx_open/agent.py` | The loop above |
| `agentx_open/screen.py` | Reads and uses windows, opens things, runs commands |
| `agentx_open/steps.py` | What the model is told, the kinds of steps, warnings and refusals |
| `agentx_open/auto.py` | Which steps still need a yes in Auto |
| `agentx_open/model.py` | Connects Ollama, LM Studio, a GGUF file or another local program |
| `agentx_open/own.py` | The short format for our own small trained model, which isn't included here |
| `agentx_open/report.py` | Writes a readable report for testers. Nothing is sent |
| `agentx/` | Small helpers: windows, hotkeys, emergency stop, website names |
| `runner/` | A ready-made Windows build of [llama.cpp](https://github.com/ggml-org/llama.cpp), which runs GGUF files. It isn't our work: it has the MIT licence, and its OpenMP part has LLVM's. Both are in the folder |

## Limits

- Drawings, games and apps that hide their buttons need a model that understands images, in Ollama or LM Studio. This part is new.
- Some models say "finished" too early. Check the result.
- It was tested on one Windows 11 laptop with English Windows.
