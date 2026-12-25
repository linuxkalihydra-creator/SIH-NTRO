# A public demo

The platform is made for one offline machine. To show it to somebody elsewhere it can also be put online, view-only.
This needs Linux with systemd, `sudo` and about 150 MB of disk space.

```bash
bash run.sh                 # once: installs what the platform needs (stop it with Ctrl+C)
bash deploy/deploy.sh       # puts the committed version online and prints two links
```

| Link | For | What it allows |
|---|---|---|
| `https://<name>.trycloudflare.com/` | everybody | Look at everything: the analysed example, a replay with its alerts, all leads, graphs, reports and exports. Uploads, analyses, monitoring, deleting and changes to the seeds are refused |
| `https://<name>.trycloudflare.com/unlock?key=...` | you | Open it once, and for 30 days that browser may change things as well. The first link can be unlocked too: **Upload dataset** asks for the part after `key=` |

The demo that is online now: https://clouds-dallas-stating-cross.trycloudflare.com/

**Do not upload real captures to it.** Whoever has the first link sees every dataset, and the traffic passes through
Cloudflare.

## What runs

| Service | What it does |
|---|---|
| `bitcoin-platform` | The platform on port 8088 of this machine only, from a copy in `/srv/bitcoin-platform`. It has a user of its own, which can write to `/var/lib/bitcoin-platform` and nowhere else, cannot see `/home` and cannot reach the internet. It may use 1 GB of memory and one and a half processors |
| `bitcoin-tunnel` | A [Cloudflare quick tunnel](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/). It connects outwards, so no port has to be opened |

| Command | What it does |
|---|---|
| `bash deploy/deploy.sh --link` | Prints the links again |
| `bash deploy/deploy.sh` | After a commit: updates the demo. Its address, key and datasets stay |
| `bash deploy/deploy.sh --remove` | Takes it offline and deletes it, with everything uploaded to it |
| `journalctl -u bitcoin-platform -u bitcoin-tunnel` | Shows what the services report |

## How long the address lasts

The name is random. It changes whenever the tunnel or the machine restarts, and Cloudflare promises no uptime. That is
enough for a presentation, but not for a link that is opened weeks later. For a lasting address, either

- use a named Cloudflare tunnel, which needs an account and a domain, or
- open the ports 80 and 443 and put a web server with a certificate in front of port 8088, for example Caddy.
