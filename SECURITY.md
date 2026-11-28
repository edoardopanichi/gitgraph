# Security

gitgraph runs a small web server on your machine while its window is open. It listens on
`127.0.0.1` only, every URL carries a random token, requests with a non-loopback `Host` header
are refused, and the page has a strict Content Security Policy. It only reads the repository
(no git command changes it, and nothing is fetched from remotes). The README's
[Architecture](README.md#architecture) section describes the design and its known limits on
machines shared with other users.

The only network access is for author pictures: commit ids and author email addresses are sent
to the repository's own GitHub or GitLab host (`--no-avatars` turns this off).

## Reporting a vulnerability

Please report security problems privately through GitHub: the repository's **Security** tab,
**Report a vulnerability**. Don't open a public issue for them. You should get an answer within
a week.
