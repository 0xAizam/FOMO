# Token hype without an X API key

X offers no key-less way to read search or timelines. Checked from this machine: Nitter is gone (nitter.net serves a shutdown page, other mirrors refuse or
do not resolve), the timeline embed is unreachable, and only the embed of a single post by id still answers. So the app reads what is genuinely open and says what it
could not see.

| Source | What it shows | Kind |
|---|---|---|
| DexScreener boosts / profiles | tokens someone **paid** to promote, their linked X / Telegram / website | promotion |
| GMGN hot searches | what people are looking up right now (rank inside its chain) | real attention |
| Followed X posts | engagement (likes, replies) of posts you add, sampled every 10 minutes, growth per hour | real reaction, for those posts only |

* Score 0-100 = paid promotion (max 30) + a fresh promotion bonus (8) + searches (30) + followed-post growth (40) + social links (10). Every point has an evidence line;
  `unknown_sources` lists what could not be read (X search always). A token with no data is `none`, never guessed.
* The very first pass cannot know when promotion started, so nothing is called "fresh" until the second pass.
* Follow a post: dashboard tab **Hype**, or `POST /api/v1/hype/posts` `{url, chain, token_address}`. The post must be public; deleted or protected posts are marked `unavailable`.
* Telegram `/hype`; API `GET /api/v1/hype`, `GET/DELETE /api/v1/hype/posts`. The worker runs `hype_loop` every 10 minutes (table `hype_posts`, migration 0020).

## Limits
Boosts are advertising: a high score from boosts means someone is paying, not that people are excited. The public embed may be blocked or change without notice.
Hype often comes right before a dump; it is not used in the picks' score (untested), only shown next to it.
