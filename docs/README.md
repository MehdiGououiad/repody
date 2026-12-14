# Documentation

Pick what you need to do. New here: start with the [project README](../README.md), then
[CONTEXT.md](../CONTEXT.md).

## Get started

| Goal                          | Read                                 |
| ----------------------------- | ------------------------------------ |
| Run Repody on a laptop        | [LOCAL.md](./LOCAL.md)               |
| Change the code and test it   | [DEVELOPMENT.md](./DEVELOPMENT.md)   |
| Review a change (house rules) | [CODE-QUALITY.md](./CODE-QUALITY.md) |

## Deploy and operate

| Goal                                                 | Read                                                                                                               |
| ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| The hosted demo on a VPS: what it is                 | [deploy/vps/README.md](../deploy/vps/README.md)                                                                    |
| Set up a server or a stack (once)                    | [deploy/vps/SETUP.md](../deploy/vps/SETUP.md)                                                                      |
| Release, staging, backups, logs, errors              | [deploy/vps/OPERATIONS.md](../deploy/vps/OPERATIONS.md)                                                            |
| Install on a client's Kubernetes or OpenShift (Helm) | [CLUSTER.md](./CLUSTER.md)                                                                                         |
| Run the model (NuExtract3 on Modal, or llama-server) | [deploy/modal/README.md](../deploy/modal/README.md) · [deploy/llamacpp/README.md](../deploy/llamacpp/README.md)    |
| Publish or pull images                               | [deploy/registry/README.md](../deploy/registry/README.md) · [CLUSTER.md, images](./CLUSTER.md#images-and-releases) |
| Test the platform on staging (three plans)           | [testing/README.md](./testing/README.md)                                                                           |

## Reference

| What                                          | Read                              |
| --------------------------------------------- | --------------------------------- |
| Every command                                 | [COMMANDS.md](./COMMANDS.md)      |
| Every setting (Core, IDP, Fraud, web)         | [deploy/ENV.md](../deploy/ENV.md) |
| Every status and its transitions              | [LIFECYCLES.md](./LIFECYCLES.md)  |
| Extraction: model requests, accuracy, limits  | [EXTRACTION.md](./EXTRACTION.md)  |
| Fraud Shield: checks and how to read a result | [FRAUD.md](./FRAUD.md)            |

## Understand

| What                                                  | Read                                                       |
| ----------------------------------------------------- | ---------------------------------------------------------- |
| The architecture: services, request flow, layers      | [CONTEXT.md](../CONTEXT.md)                                |
| Why it is built this way (decisions)                  | [adr/](./adr/README.md)                                    |
| The rules every change keeps, their checks and status | [ARCHITECTURE-PRINCIPLES.md](./ARCHITECTURE-PRINCIPLES.md) |
| Security and reporting a vulnerability                | [SECURITY.md](../SECURITY.md)                              |
| Security controls and OWASP ASVS mapping              | [SECURITY-ASVS.md](./SECURITY-ASVS.md)                     |

## Writing docs

- One page owns each topic; others link to it instead of repeating it. Commands live in
  [COMMANDS.md](./COMMANDS.md), settings in [deploy/ENV.md](../deploy/ENV.md).
- A change that alters behaviour updates the page that owns it in the same pull request
  (principle [A10](./ARCHITECTURE-PRINCIPLES.md)).
- Plain words, short sentences, no superlatives. Say what is true today, including what is
  missing.
