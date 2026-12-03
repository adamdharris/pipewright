# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue or pull request for a security problem.

Include what you found, the steps to reproduce it, the version or commit, and the impact you expect. You will get an acknowledgement as soon as the maintainer can send one, and updates until the report is resolved.

## What pipewright does with your systems

pipewright only reads. It scans repositories and runs a metadata scan of a database to build its model, and it never writes to a database. A guard in `scripts/pipewright/` refuses any statement that is not a read, and a run refuses an administrator or write-capable role. Use a read-only role for every run anyway.

Reports about any of these are in scope:

- a way to make pipewright write to, or change, a database or repository it only reads
- a way around the read-only guard or the role check
- credentials, tokens or connection details written to a run folder, a report or a log
- unsafe handling of untrusted repository or database content, such as code execution or path traversal

## Supported versions

The project is at 0.x. Only the latest release on `main` receives fixes.
