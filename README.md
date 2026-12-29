![Pixel astronomer, dragon and UFO](docs/assets/working.svg)

# Kopernikus

**A local coding agent for Apple silicon Macs and Linux.** Ask a question about your
code, fix a bug or build a feature. Kopernikus reads your project, edits files and
runs tests with a model on your own computer.

![VS Code, the browser and the terminal connect to the same local agent and model.](docs/assets/banner.svg)

## Get started

```bash
curl -fsSL https://raw.githubusercontent.com/JMittelbach/kopernikus/main/install.sh | bash
```

Run `kop` in your project folder, open the browser with `kop open`, or click the
planet in VS Code. [Requirements and installation options](docs/guide.md#install)

## From bug report to patch

```bash
kop "Fix the crash when I open an empty CSV. Add a regression test."
```

![Kopernikus locates the CSV reader, adds a failing test, fixes the code and reruns the test. You review the diff.](docs/assets/workflow.svg)

- **Check the fix.** Set `/goal pytest -q` so Kopernikus can use failing test output to guide its next edit.
- **Review changes.** Choose which actions need approval, inspect each diff and select files to commit.
- **Schedule work.** Ask an [agent](docs/guide.md#agents) to review changes every morning or check whether your results are reproducible.

![The chat groups completed steps, queues follow-ups and summarizes older context.](docs/assets/previews.svg)

<details>
<summary>Browser and terminal screenshots</summary>

![Browser chat with a file diff](docs/assets/screenshot.png)

![Terminal chat with an edit approval](docs/assets/terminal.png)

</details>

## Choose a model

Open the model menu to see what fits your hardware. Pick **Download & use** to
keep working while the next model downloads. Kopernikus switches when it’s ready.

![Pixel model cards showing Qwen4 Standard, Huihui and Mittelbach Coding alongside other local models.](docs/assets/models.svg)

[Model catalog](docs/guide.md#models) · [Mittelbach Coding](docs/qwen4-gguf.md) · [Commands](docs/guide.md#commands) · [Full guide](docs/guide.md)
