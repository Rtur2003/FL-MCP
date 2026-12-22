# Verify a download

Two questions, two checks. Is the file whole? Its checksum says so. Was it built by this project, from the code you can read? Its signature says so. The signature check covers both, so if you can run it, you need nothing else.

| Release | Checksums | Signature |
|---|---|---|
| Up to 0.6.0 | `SHA256SUMS.txt` | none |
| 0.6.1 | `SHA256SUMS.txt` | every file but `SHA256SUMS.txt` |
| After 0.6.1 | `SHA256SUMS.txt` | every file, `SHA256SUMS.txt` too |

## The signature

On every tag the release workflow signs a statement for each file: this SHA-256 was built by this workflow, from this commit. GitHub calls it an artifact attestation. The key is made for that one run and thrown away, so there is none that could be stolen later, and the statement is entered in the public log of [Sigstore](https://www.sigstore.dev/).

You need the [GitHub CLI](https://cli.github.com/) and a GitHub account (`gh auth login` once). The command is the same on Windows, macOS and Linux:

```
gh attestation verify FILE --repo Rtur2003/FL-MCP
```

It ends with an error when the file was changed or was not built in this repository. To hold it to the release workflow and one version as well:

```
gh attestation verify FILE --repo Rtur2003/FL-MCP --signer-workflow Rtur2003/FL-MCP/.github/workflows/release.yml --source-ref refs/tags/vX.Y.Z
```

## The checksums

Download `SHA256SUMS.txt` from the same release into the same folder. Files that you did not download are left out.

Windows, in PowerShell:

```powershell
Get-Content SHA256SUMS.txt | ForEach-Object {
    $sum, $name = $_ -split '  ', 2
    if (Test-Path -LiteralPath $name) {
        $same = (Get-FileHash -LiteralPath $name -Algorithm SHA256).Hash -eq $sum
        if ($same) { "ok      $name" } else { "FAILED  $name" }
    }
}
```

macOS:

```bash
shasum -a 256 --ignore-missing -c SHA256SUMS.txt
```

Linux:

```bash
sha256sum --ignore-missing -c SHA256SUMS.txt
```

Whoever can replace a file on the release page can replace the list beside it. The checksums find a broken download; only the signature finds a forged one.

## A whole release folder

```
python packaging/verify_release.py FOLDER
```

This is the check the release workflow runs. It needs a copy of the repository and Python 3.10 or later, no packages. It refuses a changed, missing, unlisted or twice listed file, a link, and a name that points outside the folder. `--partial` accepts a folder that has only some of the files.

## What this does not tell you

- **Windows and macOS do not know the project.** The desktop apps carry no paid Windows or Apple certificate, so SmartScreen and Gatekeeper can warn about them, signature or not.
- **A signature says where a file comes from, not that it has no faults.** It names the commit; the code at that commit is there to read.
