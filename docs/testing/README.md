# Testing

The automated tests run on every pull request: which commands, see
[COMMANDS.md](../COMMANDS.md#tests); where the tests live, see
[DEVELOPMENT.md](../DEVELOPMENT.md#tests).

The three plans below go further. They run against the staging stack, by hand, with scripts under
`benchmarks/` that can run again with one command. Each plan says what it covers, how to run it,
and its limits.

| Plan                                  | Covers                                                                                    |
| ------------------------------------- | ----------------------------------------------------------------------------------------- |
| [Part 1: end to end](./end-to-end.md) | Hard documents, IDP accuracy, Fraud, rules, hostile files, abuse, failures, load, replay  |
| [Part 2: every module](./modules.md)  | Sign-in, access requests, accounts, workflows, cases, pipelines, credits, audit, releases |
| [Part 3: users and UX](./ux.md)       | Personas, the ideal journeys, the UI against them, accessibility, sessions                |

Staging only: never run them against production. The model costs GPU time; use the stub
(`benchmarks/staging/stub.sh on`, then `off`) unless a test needs the real model.
