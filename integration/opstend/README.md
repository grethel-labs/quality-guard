# OpsTend adapter

`adapter.yaml` describes quality-guard as an application for
[OpsTend](https://github.com/grethel-labs/opstend): the controller (`server`) and one
runner (`runner`) as two services of one application, from the image of a release.
Each release carries `opstend-adapter.yaml`: this file with the release's version and
the image pinned to its digest. OpsTend's catalog takes that asset over unchanged.

## How the parts find each other

- The server makes its own authority and certificate at the first start, for the host of
  `public_url` and the name `server`.
- OpsTend makes up `runner_token` and gives it to both parts. The server registers the
  runner `local` with it (`--local-runner`). The runner fetches the server's authority
  from the server and takes it only with a proof under that token
  (`--ca-from-server`), then signs in with the token. The parts share no volume: with
  `--userns=auto` each has user IDs of its own.
- The runner starts each check in a sandbox of its own: rootless Podman inside its
  container, from the tools' files in the image, without network and with a read-only
  root. For that its service sets `nested_containers: true`, which needs OpsTend with that
  field. OpsTend then adds `--security-opt=unmask=/proc/*` and, on hosts with AppArmor,
  starts it under its profile `opstend-nested`, which allows user namespaces and the
  mounts of a container inside them. Podman 4.7 or newer.

## Tried and not tried

Tried on 2026-12-12: the adapter is valid for OpsTend's adapter model, and the commands
OpsTend builds from it pass OpsTend's agent rules. On Debian 13 with Podman 5.4.2 and
AppArmor, both parts ran with exactly those commands, rootful, the runner under
`opstend-nested`; the runner took the authority, asked for work, and its sandbox started
sealed in. `scripts/e2e.py --image` passes all steps against Forgejo with the same
container options under rootless Podman.

Not tried yet: an installation through OpsTend itself, which needs this adapter in its
catalog and the image of a release, and Ubuntu's restriction of user namespaces.
