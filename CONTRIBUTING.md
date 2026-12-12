# Contributing to DeepOps

1. Fork the repository, branch from `main` and run `scripts/setup.sh`, which installs the
   locked tools and the git hooks.
2. Change the code, its tests and its page under `docs/` together.
3. Run `scripts/check.sh`, every check CI runs ([testing](docs/deepops/testing.md)).
4. Open a pull request. A change that affects a deployment needs the validator's output
   from a GPU cluster in the description.

## Rules

- The repository is public and site-agnostic: no host names, addresses, hardware or
  partition names, accounts or secrets of a site, in code, tests, docs or commit messages.
- A commit message is `<type>(<scope>): <summary>`, at most 72 characters, then a blank
  line and a body wrapped at 72, in plain ASCII. The hooks check it.
- An external package is installed as its own documentation for the pinned version says,
  with the source in [`conformance/`](docs/deepops/conformance.md).
- The working rules in full are in [AGENTS.md](AGENTS.md).

Contributions are accepted under the repository's [license](LICENSE).
