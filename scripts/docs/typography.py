"""The marks no text people read may hold, in any repository's READMEs and in every
docs site's pages (docs/deepops/docs-site-writing.md): one list, read by
scripts/docs/readmes.py and scripts/docs/site/checks.py. Standard library only."""

BANNED = {"—": "an em dash", "–": "an en dash", "·": "a middle dot", "…": "an ellipsis"}
