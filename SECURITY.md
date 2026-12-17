# Security

gitgraph runs a small web server on your machine while its window is open. It listens on
`127.0.0.1` only, every URL carries a random token, requests with a non-loopback `Host` header
are refused, and the page has a strict Content Security Policy. Browsing only reads the
repository. Git commands that change it (commit, stash, discard, checkout, pull) or talk to a
remote (fetch, pull, push) run only when you press their button: such requests must come from the page
itself (exact `Origin`, JSON body) and name the exact files the page showed you. Opening a
file never runs executables or scripts. A second gitgraph can add a tab to an open window only
by proving it knows a secret kept in a private (0600) file. The README's
[Architecture](README.md#architecture) section describes the design and its known limits on
machines shared with other users.

On Windows and Linux the app window's browser (its own profile, separate from your browsing)
stays running without windows for a while after gitgraph ends, so it opens faster next time
(`GITGRAPH_KEEP_BROWSER=0` turns this off). It is quit by a small gitgraph process that
only ever ends browser processes started with gitgraph's own profile folder.

The only other network access is for author pictures: commit ids and author email addresses are sent
to the repository's own GitHub or GitLab host (`--no-avatars` turns this off).

## Reporting a vulnerability

Please report security problems privately through GitHub: the repository's **Security** tab,
**Report a vulnerability**. Don't open a public issue for them. You should get an answer within
a week.
