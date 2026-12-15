# Code-signing TRA Trading (recipe — not yet active)

**Status:** the shipped `TraTrading.exe` and `TraTrading-Setup.exe` are
currently **unsigned**. Every recipient sees Windows SmartScreen's
"Windows protected your PC — unknown publisher" prompt on first run and
clicks **More info → Run anyway** (the installed README says so). The
`MyAppPublisher` string in the installer is self-declared, not
certificate-backed.

This document is the exact recipe for when you decide to buy a signing
identity. Nothing here runs today — it's a one-time setup plus two build
steps.

## 1. Pick a signing identity (a purchase decision)

| Option | Cost | SmartScreen reputation | Notes |
|---|---|---|---|
| **Azure Trusted Signing** (recommended) | ~$10/month | Good standing quickly | Microsoft-managed certs; needs an Azure account + identity validation (individual or org). Signs via `signtool` with the Trusted Signing dlib. |
| OV code-signing cert (Sectigo, DigiCert, …) | ~$100–200/yr | Builds **gradually** with download volume — early recipients still see the warning for a while | Delivered on a hardware token or cloud HSM since June 2023 rules. |
| EV code-signing cert | ~$300–400/yr | **Instant** reputation — no warning from day one | Hardware token / cloud HSM required; org validation is stricter. |

## 2. One-time machine setup

- Install the Windows SDK (for `signtool.exe`) — already present if
  Visual Studio Build Tools are installed. Find it:
  `where signtool` or look under
  `C:\Program Files (x86)\Windows Kits\10\bin\<ver>\x64\signtool.exe`.
- Install/enroll the cert per your provider (Azure Trusted Signing:
  install the `Microsoft.Trusted.Signing.Client` dlib + create a
  `metadata.json` pointing at your endpoint/account/profile).

## 3. Build-order change (the important part)

Signing slots into the existing build chain **between PyInstaller and
ISCC**, and Inno signs the installer + uninstaller itself:

```
pnpm build
  → PyInstaller (backend/tra_trading.spec)
  → signtool sign TraTrading.exe          ← NEW step 1
  → ISCC installer/tra_trading.iss        ← [Setup] SignTool= signs
                                             Setup.exe + uninstaller
  → SHA-256 (hash AFTER signing — signing changes the bytes!)
```

> Note: `tra_trading.spec`'s `codesign_identity` field is **macOS-only**
> in PyInstaller — on Windows signing is always an external signtool
> step after the exe is built.

### Step 1 — sign the PyInstaller exe

Classic cert (token/HSM-backed, cert in the store):

```powershell
signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 `
  /n "<Your Certificate Subject Name>" `
  D:\Claude\trading-bot\backend\dist\TraTrading.exe
```

Azure Trusted Signing:

```powershell
signtool sign /fd SHA256 /tr http://timestamp.acs.microsoft.com /td SHA256 `
  /dlib "C:\path\to\Azure.CodeSigning.Dlib.dll" `
  /dmdf "C:\path\to\metadata.json" `
  D:\Claude\trading-bot\backend\dist\TraTrading.exe
```

Always include a **timestamp** (`/tr … /td SHA256`) so signatures stay
valid after the cert expires.

### Step 2 — let Inno sign the installer + uninstaller

In `installer/tra_trading.iss` `[Setup]` section, add:

```ini
SignTool=mysign
SignedUninstaller=yes
```

and register the tool once with the ISCC command line (or Inno IDE →
Tools → Configure Sign Tools):

```powershell
ISCC.exe "/Smysign=signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /n $q<Your Certificate Subject Name>$q $f" `
  installer\tra_trading.iss
```

### Step 3 — re-hash

`dist/TraTrading-Setup.SHA256SUMS` must be regenerated **after**
signing — the signature changes the file bytes.

## 4. Verify

```powershell
signtool verify /pa /v backend\dist\TraTrading.exe
signtool verify /pa /v dist\TraTrading-Setup.exe
```

Both must report a valid chain + timestamp. Then install on a clean
machine/account: with EV (or established OV/Trusted Signing reputation)
the SmartScreen "unknown publisher" prompt is gone and the publisher
name comes from the certificate.

## 5. Until then

`SHARE.md` (shipped as the installed README) keeps the honest interim
instruction: SmartScreen will warn once per binary — click
**More info → Run anyway**.
