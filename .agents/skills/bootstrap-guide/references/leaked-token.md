# If a token is pasted into the chat

If you see something shaped like a token (`gh` plus one letter and `_`, such as `ghp_`, `gho_`,
`ghu_`, `ghs_` or `ghr_`, or `github_pat_`, followed by many characters), or a private key, or a
40-character hexadecimal string where a token is expected, in the user's message, a command's output
or a file, stop the bootstrap flow at once.

- Never use the value: do not put it in any command, file or environment variable, do not store it
  and do not repeat it back. Do not quote it in your reply, even partly. For a file, tell the user
  where it was found.
- Treat it as leaked, because the chat may be logged or kept.

Tell the user, in your own words, to do these steps outside the chat: revoke the token (or, for an
App's private key, generate a new key, delete the leaked key right away (GitHub keeps at least one
key per App, so the new one must exist first), then set the secret again with the new key; board
sync fails until the secret is set) on GitHub. For a board secret, create a new token where one is needed and set it again as a secret in a separate
terminal window (not the agent's shell or `!`) or on the Actions secrets page, as in
[Board credentials](../../../../docs/bootstrap.md#board-credentials). A token that is not a board
secret is replaced wherever it was used; it does not go into a board secret. The steps, including the
App private key and the GitHub CLI's own token, are in
[Revoke and replace a leaked token](../../../../docs/bootstrap.md#revoke-and-replace-a-leaked-token).

If it was pasted into the chat, suggest that the user delete the message containing the value from
the chat history, if their tool allows it. Continue the loop only after the user says the old token
is revoked and, for a board secret, that the new secret is set; then confirm it from
`details.secrets` as in [Board token](board.md#board-token).
