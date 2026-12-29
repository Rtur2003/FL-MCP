# FL Studio for Claude Code

Control FL Studio from Claude: produce tracks fast, mix and master with measurements, drive any plugin in real units, and do what the scripting API cannot.

```
/plugin marketplace add Rtur2003/FL-MCP
/plugin install fl-studio@fl-mcp
```

The plugin starts the `fl-mcp` server through `uvx` (install [uv](https://docs.astral.sh/uv/)
first) and adds 19 skills:
**setup**, **produce**, **compose**, **sample**, **transcribe**, **mix**, **plugins**, **automation**, **drums**, **bass**, **arrange**, **sound**, **vocal**, **reference**, **master**, **deliver**, **review**, **safe** and **handoff**.

It also adds 4 subagents: `mix-engineer`, `producer`, `mastering-engineer` and `project-reviewer`.

The skills are generated from the playbooks packaged with the server
(`src/fl_mcp/data/guides`). Every other MCP client reads the same text through the tool call
`fl_api module=guide query=<topic>`, the resources `fl://guide/<topic>` and the server's prompts.

The first start downloads the Python packages (numpy and scipy for the audio tools take a
minute). Warm the cache once so the client does not time out waiting:
`uvx --python 3.12 --from "fl-mcp[audio] @ https://github.com/Rtur2003/FL-MCP/archive/main.zip" fl-mcp doctor`, or set
`MCP_TIMEOUT=120000` for Claude Code.

FL Studio itself needs a one-time setup (virtual MIDI port, controller script): run
`/fl-studio:setup` or `fl-mcp setup`, then `fl-mcp selftest`.

Do not edit `skills/` by hand: change the guide and run `python scripts/build_plugin.py`.
