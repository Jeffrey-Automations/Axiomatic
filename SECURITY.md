# Security policy

## Supported versions

Security fixes are applied on the default branch. This project is
not published as a versioned library. Older snapshots are not supported.

## Reporting a vulnerability

Do not open a public issue, pull request, or discussion for a suspected
vulnerability.

Report it privately through **GitHub Security Advisories**: open the
repository's Security tab and choose **Report a vulnerability**. Only the
reporter and the maintainers can see the report.

Include the affected version, platform, impact, and steps to reproduce.
Do not attach credentials, tokens, or unredacted logs.

The maintainers aim to acknowledge a report within 5 business days, and
to coordinate a fix and disclosure within 90 days. There is no bug-bounty
promise.

## Operational notes

Commands that change the machine are limited to the owner. Shell commands
for that owner are argument lists passed to PowerShell or ``sh``. Do not
extend that path to input from anyone else.

Keep credentials in gitignored files. Files named as examples are
placeholders. Do not commit tokens. The dashboard's status pages are
read-only. Its optional command console is off by default, listens on
loopback only, and needs the one-time link the dashboard prints at startup.
Treat that link like a credential.
