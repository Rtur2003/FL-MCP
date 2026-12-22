# FL-MCP in CrownCode

CrownCode is the showroom: a Next.js site with a project catalog. FL-MCP stays in its own repository, with its own releases and CI. CrownCode shows it on the page `/fl-mcp`, which explains what it does, gives the setup steps and links to the source.

Do not move the server code into the CrownCode repository: it is released as a Python package and has tests of its own.

## Keeping the page true

CrownCode's `PRODUCT.md` says that a project's status must stay truthful. After a release of FL-MCP:

1. Take the version and its date from [CHANGELOG.md](../CHANGELOG.md), and set `updated` in `platform/config/product-catalog.ts`.
2. Take what works, and where it was tested, from [CAPABILITIES.md](CAPABILITIES.md). Linux under Wine and the macOS desktop control are tested on pretend systems only; the page must not say more than that.
3. Take the setup commands from the [README](../README.md) as they are. `fl-mcp` is not on PyPI, so a shorter command would install somebody else's package.
4. Change the English and the Turkish text together.
5. Publish only screenshots and recordings of the real Studio and the real FL Studio.

FL-MCP is free and under the MIT licence. The page names no price.
