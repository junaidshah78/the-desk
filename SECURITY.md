# Security

## Report a problem

Please don't open a public issue for a security problem. Use **Security > Report a vulnerability** on this repository to report it privately. If that button is missing, open an issue that only asks for a private contact, with no details.

## Keep your setup safe

- The dashboard listens only on `127.0.0.1` and has no login. Don't expose it to the internet or change it to `0.0.0.0`.
- API keys belong only in `.env`, which git ignores. If a key is ever committed, revoke it right away. Deleting the file is not enough.
- The bundled `last30days` skill can read browser cookies for some social sites when you set that up. It is optional, and The Desk works without it.
