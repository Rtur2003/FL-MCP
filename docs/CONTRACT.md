# The contract

Two things of FL-MCP are used by programs that are not updated together with it: the **tool schemas**, which clients, saved prompts and agents call by name, and the **bridge protocol** between the server and the controller script inside FL Studio, which can come from different releases. Both are frozen in one file, `src/fl_mcp/data/contract.json`, and both follow [semantic versioning](https://semver.org/).

The promise starts with version 1.0.0. Until then the file already records the state of the code, and a change to it is still allowed in any release; [MIGRATION.md](MIGRATION.md) says what each release changed.

## What is covered

| Part | In the file | Version |
|---|---|---|
| Tools | The 14 always-on tools and the optional `fl_desk`: name, description, annotations, every parameter with type, values, limits and default, and which are required | `SCHEMA_VERSION` in `contract.py` |
| Size | The most characters the always-on tools may take as JSON (`max_chars`) | `SCHEMA_VERSION` |
| Link | Controller numbers, channels, both checksums, file names, the largest request and answer, the fields around a request, an answer and the handshake | `PROTOCOL_VERSION` in `bridge.py` |
| Commands | Every command of the script with the fields it reads, the ones it cannot do without and the words it tells apart; the settable properties; the keys; the FL API modules `fl_call` reaches | `PROTOCOL_VERSION` |

`PROTOCOL_VERSION` is made of two numbers the script already sends in its handshake: `PROTO` is the major version and the script's revision is the minor one, so protocol 1.9.0 is `PROTO` 1 with script v9.

Not covered:

- **The text a tool answers.** The tools declare no output schema. A field that is renamed or removed is named in `CHANGELOG.md`, but no version step is promised for it.
- **The functions behind `fl_call`.** The modules are ours, what is in them belongs to FL Studio and differs between its builds; `fl_api(module="live")` lists them.
- The command line, environment variables, tool profiles, the Studio window, MCP resources and prompts, and the Python modules.

## What each step means

The rule for a tool: a call that works today must work the same after a minor or a patch release.

| Step | Tools | Protocol |
|---|---|---|
| **Major** | A tool, parameter or value is removed; a parameter becomes required, or a new one is; a type, a limit or a list of values gets narrower; a default changes; a hint loses what a client may rely on (`readOnlyHint` or `idempotentHint` no longer true, `destructiveHint` or `openWorldHint` no longer false); an always-on tool becomes optional | A command, field, word, property, key or module is removed; a field becomes required; the framing, a checksum or a file name changes; a request or an answer may be less long |
| **Minor** | A tool, an optional parameter or a value is added; a type or limit gets wider; a parameter is marked as deprecated; `max_chars` goes up | A command, field, word, property, key or module is added; a longer request or answer is allowed |
| **Patch** | Only text changed | Does not occur: a new script revision is a minor step |

A schema keyword the comparison does not know counts as major until a rule for it is written.

The version of the package takes at least the larger of the two steps.

## Which script works with which server

The server asks once per connection and compares the script's version with its own.

| Script in FL Studio | What happens |
|---|---|
| Same `PROTO`, same or later revision | Works. A later script has everything an earlier server uses. |
| Same `PROTO`, earlier revision | Refused before the first command: run `fl-mcp install`, restart FL Studio. |
| Earlier `PROTO` | The same. |
| Later `PROTO` | Refused: update the server, or run `fl-mcp install` to put its own script back. |

## Taking something out

1. A minor release adds what replaces it and marks the old one. A parameter gets `Field(deprecated=True)`, which clients see as `"deprecated": true` in the schema; a tool or a value, for which JSON Schema has no mark, says so in its description. `CHANGELOG.md` lists it under Deprecated. It keeps working as before.
2. It stays for the rest of that major version.
3. The next major release removes it, and `MIGRATION.md` says what to call instead.

A command of the script goes the same way: it stays in the script until `PROTO` goes up.

## Changing the contract

```
python -m fl_mcp.contract                  # what differs from the frozen file, and which step that is
python -m fl_mcp.contract --update         # write the file
python -m fl_mcp.contract --against FILE   # compare with the contract of a release
```

1. Change the code and run the first command.
2. Raise `SCHEMA_VERSION` in `contract.py` by the step it names. For the protocol raise `SCRIPT_VERSION` in `bridge.py` and `VERSION` in the script together, and for a breaking change `PROTO` in both.
3. Run `--update`. It refuses while a version is too low, while the server and its script disagree, or while the tools are over `max_chars`.
4. Commit the file with the code. In review its diff has one line for each parameter or command that changed.

One release needs one step however many changes are in it. Give the last release's file, and the steps are counted from there:

```
git show v1.0.0:src/fl_mcp/data/contract.json > last.json
python -m fl_mcp.contract --against last.json --update
```

The tag is an example: the file is in every release from the first one that has a contract.

`tests/test_contract.py` runs with every build. It fails when the code and the file differ, when the server and its script do not speak the same protocol, and when the tools are too large.

## What the check cannot see

- **A change of meaning.** A parameter that keeps its name and type but does something else passes. That is a major change too, and only review finds it.
- **A version step that was edited in by hand.** The tests compare the file with the code, not with the last release: use `--against` before a release.
- **A field that is needed only in some cases.** `needs` lists the fields a command reads on every call. One that is needed for a single action is listed under `reads` like an optional one.
- **A command that is written differently.** The script's side is read from its source, because its imports exist only inside FL Studio. When a rewrite that changes nothing for the server shows up as a removed word or field, the reader in `contract.py` needs to learn the new form; the version stays.
