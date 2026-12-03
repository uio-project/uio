# Installation

## Prerequisites

- **Python 3.11 or later.** uio uses `tomllib` from the standard library (added in 3.11) and type annotation syntax that requires 3.11+. Check your version with `python3 --version`.
- **pip.** Comes with every standard Python installation.

You do not need Node.js to use uio's core features. Node.js is only needed if you want GitHub MCP server integration (see [MCP integration](08-mcp.md)).

---

## Install from PyPI

```bash
pip install uio-ai
```

The PyPI package is named `uio-ai`; the installed CLI command is `uio`.

Verify the installation:

```bash
uio --version
# uio, version 0.1.0rc2
```

---

## Optional: dev extras

The `dev` extras add the test runner and linter used during development:

```bash
pip install "uio-ai[dev]"
```

This installs `pytest` and `ruff`. You only need this if you are running the test suite or contributing to uio itself.

---

## Install from source

For contributors or to run unreleased code:

```bash
git clone https://github.com/uio-project/uio.git
cd uio
pip install -e ".[dev]"
```

The `-e` flag installs in editable mode — changes to the source tree take effect immediately without reinstalling.

Verify the test suite passes:

```bash
pytest
# 150+ tests, no API keys required
```

---

## Shell completion

uio can generate completion scripts for bash, zsh, fish, and PowerShell. Add the appropriate line to your shell's startup file.

**bash** — add to `~/.bashrc`:
```bash
eval "$(uio completion bash)"
```

**zsh** — add to `~/.zshrc`:
```bash
eval "$(uio completion zsh)"
```

**fish** — add to `~/.config/fish/config.fish`:
```fish
uio completion fish | source
```

**PowerShell (pwsh)** — add to your `$PROFILE`:
```powershell
uio completion pwsh | Out-String | Invoke-Expression
```

To find your profile path: `echo $PROFILE`. Create it if it doesn't exist: `New-Item -Path $PROFILE -Force`.

Restart your shell or source the file to activate completion. You can then press Tab to complete `uio` subcommands, agent names, and flags.

---

## Windows (PowerShell)

uio works natively on Windows via PowerShell. On Windows, `run_command` is automatically routed to `powershell.exe` instead of `cmd.exe`, and the LLM is told to emit PowerShell-style commands. No extra configuration is required.

### Install Python

Download Python 3.11+ from [python.org](https://www.python.org/downloads/) or install via winget:

```powershell
winget install Python.Python.3.11
```

Check your version:

```powershell
python --version
```

### Install uio

```powershell
pip install uio-ai
```

If `pip` isn't on your PATH after install, use:

```powershell
python -m pip install uio-ai
```

### Setting environment variables

Use PowerShell syntax for API keys. Temporary (session only):

```powershell
$env:GEMINI_API_KEY = "your-key-here"
$env:GITHUB_PERSONAL_ACCESS_TOKEN = "ghp_..."
```

To persist across sessions, set them permanently via the System Properties GUI, or:

```powershell
[System.Environment]::SetEnvironmentVariable("GEMINI_API_KEY", "your-key-here", "User")
```

### PATH issues

If `uio` isn't found after install, the Scripts directory is not on your PATH. Add it:

```powershell
# Find where pip installed the scripts
python -m site --user-site
# Typically: C:\Users\<you>\AppData\Roaming\Python\Python311\Scripts

# Add to your PowerShell profile so it persists
Add-Content $PROFILE "`n`$env:PATH = `"C:\Users\<you>\AppData\Roaming\Python\Python311\Scripts;`$env:PATH`""
```

Or simply call uio via Python directly: `python -m uio`.

### Forcing a specific shell

If you need to run bash-style commands (e.g. in WSL or Git Bash), use `--shell`:

```powershell
uio agent run my-agent --shell bash    # bash in WSL/Git Bash
uio agent run my-agent --shell pwsh    # PowerShell Core (default on Windows)
uio agent run my-agent --shell powershell  # Windows PowerShell 5.x
```

---

## First-time setup

After installing, run `uio config show` to see what providers are available:

```
$ uio config show

Provider routing chain:

  gemini      ✗  GEMINI_API_KEY=(not set)
  anthropic   ✗  ANTHROPIC_API_KEY=(not set)
  openai      ✗  OPENAI_API_KEY=(not set)
  ollama      ✓  (no key required)  [in routing chain]

Default models:

  PROVIDER    LARGE (default)                     SMALL
  --------    ---------------                     -----
  gemini      gemini-2.5-flash                    gemini-2.5-flash-lite
  ...

Settings:

  Dirs:         agents=.uio/agents
                skills=.uio/skills
                prompts=.uio/prompts
  Cost ledger:  uio_cost.jsonl
  Timeout:      300s
```

A `✗` next to a provider means its API key is not set — that provider is skipped in the auto-routing chain. Ollama is always available as a fallback (it needs no key, but the Ollama process must be running locally).

Set at least one API key before running agents:

```bash
# bash/zsh
export GEMINI_API_KEY=your-key-here

# PowerShell
$env:GEMINI_API_KEY = "your-key-here"
```

See [Providers](07-providers.md) for detailed setup instructions for each provider.

---

## Troubleshooting

**`ModuleNotFoundError: No module named 'google.genai'`**

The `google-genai` package is a dependency of uio and should install automatically. If it didn't:

```bash
pip install google-genai
```

**`ModuleNotFoundError: No module named 'openai'`**

```bash
pip install openai
```

**`uio chat` connects but Ollama returns a connection error**

The Ollama process must be running. Start it with `ollama serve`. The default endpoint is `http://localhost:11434/v1`. If your Ollama instance runs elsewhere, set `OLLAMA_BASE_URL`.

**`uio: command not found` (Linux/macOS)**

The `uio` script is installed into your Python environment's `bin/` directory. If that directory is not on your `PATH`, either:
- Activate a virtual environment: `source .venv/bin/activate`
- Or add the directory to PATH: `export PATH="$HOME/.local/bin:$PATH"` (for user-level installs)

**`uio` not recognised after install (Windows)**

The Scripts directory is not on PATH. See the [Windows](#windows-powershell) section above for instructions.

**Execution policy error on Windows**

PowerShell may block the completion script. Relax the policy for the current user:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

**Python version is 3.10 or older**

uio requires Python 3.11+. Install a newer version via your OS package manager, `pyenv`, or `deadsnakes` PPA (Ubuntu). On Windows: `winget install Python.Python.3.11`.
