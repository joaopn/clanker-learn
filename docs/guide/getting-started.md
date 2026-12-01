---
title: Getting started
parent: User guide
nav_order: 1
---
# Getting started

clanker-learn runs as one Docker container on a Linux machine, started with Docker Compose from a copy of the repository. Inside it are a Docker daemon of its own, which runs a sandbox for each of your projects, and the services that make the page: a broker, a web server and the tutor service. Nothing is installed on the machine itself but the image and two volumes.

## What it needs

- **A Linux machine with Docker and Docker Compose.**
- **A Claude subscription**, for Claude Code; or, for pi, an account with a provider pi supports, logged in inside each project that uses it. See [Agents and software](agents.md).
- **The internet**, for the first start and while you work: the sandboxes reach it.
- **A few gigabytes of disk.** Each project has its own copy of Claude Code (about 400 MB), of pi if you give it pi (about 270 MB), and of the editor (about 350 MB), besides what you install in it.
- **[Sysbox](https://github.com/nestybox/sysbox)**, if you can: the container runs its own Docker daemon, and sysbox is the safer way to allow that. Without it clanker-learn runs in privileged mode. See [Sysbox or privileged](configuration.md#sysbox-or-privileged).

## Set it up

```
git clone https://github.com/joaopn/clanker-learn.git
cd clanker-learn
./setup
```

`./setup` asks a few questions, one at a time. Each shows the value it has now (the default the first time); Enter keeps it.

1. **The mode**: `sysbox` or `privileged` (see [Sysbox or privileged](configuration.md#sysbox-or-privileged)). It offers sysbox when Docker on the machine has sysbox's runtime (`sysbox-runc`) and privileged when it has not, and refuses sysbox where Docker cannot run it.
2. **The address to publish on**: `127.0.0.1` (this machine only, the default), the machine's tailnet address when it is in a [Tailscale](https://tailscale.com) tailnet, its other addresses, `0.0.0.0` (every address), or one you type. `0.0.0.0` comes with a warning: the page still asks for the password, but the raw TCP ports and the status port have no login, so anyone on the machine's networks (a public one included) can reach them.
3. **The ports**: keep them (the page on 7788, the web-app tabs on 11100-11164, the raw TCP ports on 11200-11299, the status port on 8080), or choose each.
4. **A trusted certificate** from Tailscale, when you chose the tailnet address (see [A trusted certificate](configuration.md#a-trusted-certificate)).

Then it shows what it will write and asks `Write .env and start clanker-learn now (docker compose up -d)? [Y/n]`. `.env` holds this machine's settings; git ignores it, so `git pull` leaves it alone. Run `./setup` again whenever you want to change a setting: it asks the same questions, showing your answers. Its flags, for a script, are in [Configuration](configuration.md#the-setup-command).

## Start it

`./setup` starts clanker-learn when you answer yes to its last question. The first time, this builds the image (a few minutes, with the internet), then starts the container. `./setup` waits for the page to answer, then prints the set-up code for the first password and the address to open.

If you answered no, start it later with `./setup --start` (which also prints the set-up code), or with `docker compose up -d` in the copy of the repository. `docker compose up`, without `-d`, starts it in the foreground and shows its log; `Ctrl-C` stops it. The log of a container in the background is in `docker compose logs`.

The container is called `clanker-learn`, so every `docker exec clanker-learn …` in this guide works from anywhere on the machine. The `docker compose …` commands are run in the copy of the repository.

It restarts by itself (`unless-stopped`): after a reboot of the machine or a restart of Docker it starts again, unless you stopped it, and the projects that were running come back.

## The first start

The first start builds and fetches what clanker-learn needs, once:

1. The container applies its guard rules, starts its Docker daemon and runs a self-test. This takes seconds.
2. The web server's image is built, then the page answers. Then the tutor service's image is built.
3. The sandbox image is built.
4. Claude Code and the editor (code-server) are fetched, each in a throwaway container, and kept on the data volume.

With a fast connection it takes about five minutes; the page answers after half a minute. A project cannot be given Claude Code or the editor before they are fetched. pi is not fetched at the first start: you fetch it when you want it, with **Pull** on its row in **Settings → Software**.

To watch the steps, ask the status port:

```
curl -s http://127.0.0.1:8080/state.json
```

| Key | Says |
|---|---|
| `state` | `ready` once the container is up (`refused`, with a reason, if it would not start: see [When it refuses to start](troubleshooting.md)) |
| `broker` | `up` once the broker answers |
| `web`, `tutor` | `preparing: …`, then `up` |
| `sandbox_image` | `preparing: …`, then `ready` |
| `agents` (Claude Code), `editor` | `pulling`, then `ready: <version>` |

A step that failed says `down: <why>` or `failed: <why>`. The log says the same as it happens (`docker compose logs`, or `docker logs clanker-learn` from anywhere; add `-f` to follow it).

## The first password

`./setup` prints the set-up code once the page answers:

```
No password is set yet. The set-up code is:

    <the code>
```

Open the address it prints (**https://127.0.0.1:7788/** by default) in a browser. The certificate is clanker-learn's own, made at the first start and signed by nobody else, so the browser warns the first time: accept it for that address. (To get a certificate the browser trusts, see [A trusted certificate](configuration.md#a-trusted-certificate).) While no password is set, the page asks for the set-up code and a new password of at least 8 characters.

The code is new at every start and good until the container stops or a password is set. Ten wrong codes within a minute shut it for a minute. To read it again, in the copy of the repository:

```
docker compose logs clanker-learn | grep 'The set-up code is'
```

Or set the password from the machine, without the code. It asks for the password twice, without showing it:

```
docker exec -it clanker-learn cl passwd
```

To give it on standard input instead (for a script):

```
printf '%s' 'the new password' | docker exec -i clanker-learn cl passwd
```

`cl passwd` also changes a password that is set, and ends every session. There is one password and no user accounts: clanker-learn is for one learner.

## The first visit

The first time you log in with no projects, a short tour shows where things start. A card says what clanker-learn is: press **Show me** to follow it, or **Skip**. The tour then lights one part of the page at a time, with a short note beside it; the lit part works as usual, so you can do each step as you go:

1. **The Claude token (optional)**: Settings → Tutor. Paste a token made with `claude setup-token`, press **Set** and **Test**, or go on without one: each project's tutor then uses the project's own login, made with `claude` in its Shell.
2. **Your brief**: Knowledge → Your briefs, what every tutor knows about you before a lesson. Write your background there in your own words; tutors add goals and preferences from what you tell them, and you can change any of it (see [Knowledge](knowledge.md)).
3. **Your first project**: **+ New project** in the sidebar. The tour waits while the New project box is open and goes on once the project is made.
4. **Goals**: the message box of the new project's Goals conversation. Tell the tutor what you want to learn; it proposes a study plan, and the lessons appear under the project once you approve it.

**Next** and **Back** move between the steps, **Skip tour** or Esc ends it, and **Done** closes it at the end. Later, the first time an approved plan shows **Build all**, a small note beside it says what it does; it goes with any click.

Finished or skipped, the tour stays away for as long as the browser tab is open. It comes back at a later login only while you have no project yet. To see it again at any time, press **Show the tour again** in Settings → Interface.

## Opening the page

Log in at the address `./setup` printed (**https://127.0.0.1:7788** by default). The password never leaves the browser: the page sends a proof made from it. A login lasts a working day (8 hours).

The page opens with the tab strip across the top. Its first tab, **Projects**, shows the sidebar: your projects, each with its lessons under it, and at the bottom **+ New project**, **Knowledge**, **Settings** and **Log out**. Press **+ New project** to make your first one: see [Projects and sandboxes](projects.md), then [Goals and the study plan](goals-and-plans.md).

By default the page is published on the machine's loopback address only, so it can be reached from that machine and no other. To reach it from another machine, run `./setup` again and choose another address.

## Updating

An update is a new image on the same volumes. Make a [backup](backups.md) first. Then, in your copy of the repository:

```
git pull
docker compose up -d
```

`docker compose up` builds the image again and, when it changed, makes the container again from it. Your projects, conversations, password and settings are on the volumes and in `.env`, and stay. The same goes for a change you make to the code yourself; with nothing changed, the build is cached and the running container is left alone.

At the first start after an update:

- The images of the web server, the tutor service and the sandboxes are built again if their definition changed, and the web server's and the tutor service's containers are made again. The tutor's database is brought up to date by the tutor service.
- The fetched Claude Code, pi and editor stay. If the new version of the repository names newer versions, **Settings → Software** says so, and **Pull** fetches them.
- Existing projects keep their containers until you recreate them: **Recreate** in a project's [Config box](projects.md#the-config-box) gives it a container from the new sandbox image, keeps its workspace and home folder, and runs its setup recipe. Something a newer sandbox image makes possible is refused in a project made before it, with the sentence that the project must be recreated first.
- A setting added to `.env.example` by an update is not added to an `.env` that exists: its default in `compose.yaml` applies.

## Stopping and uninstalling

| To | Run |
|---|---|
| Stop (every sandbox is stopped first) | `docker compose stop` |
| Start again (the projects that were running come back) | `docker compose start` |
| Remove the container, keep the volumes | `docker compose down` |
| Make it again, with everything that was there | `docker compose up -d` |
| Uninstall: remove the container, both volumes and the image | `docker compose down -v --rmi local` |

A stopped clanker-learn stays stopped after a reboot, until you start it.

**`-v` removes the volumes, and with them every project, conversation and backup, for good.** Copy out any backup you want to keep first (see [Backups and restore](backups.md)).

## Where your data is kept

In two named volumes, and nowhere else. They outlive the container.

`clanker-learn-data`, mounted at `/data`, keeps everything that is yours:

| Folder | Holds |
|---|---|
| `projects/<name>` | Each project's workspace (`/workspace` in its sandbox). |
| `homes/<name>` | Each project's home folder (`/home/learner`), with its copies of Claude Code, pi and the editor, their logins and sessions. |
| `core/` | Each project's record, keys and ports; the secret the web server and the tutor service share. |
| `tutor/` | The tutor service's database (lessons, conversations, plans, what the tutor keeps about you), the Claude token set in Settings, and the keys the tutor logs in to each sandbox with. |
| `broker/` | The password's hash and a log of logins and changes. |
| `web/` | The page's certificate and which tab is on which port. |
| `dist/` | The fetched Claude Code, pi and editor. |
| `versions.local.env` | The versions you raised in Settings. |
| `backups/` | The backups. It is made at the first start, empty. |

`clanker-learn-docker`, mounted at `/var/lib/docker`, keeps the inner Docker's images and each project's container, which holds what was installed in the sandbox outside its workspace and home folder.

## Moving an install made with `docker run`

An earlier version of these instructions started clanker-learn with `docker build` and `docker run`. To move such an install to Compose, remove its container (the volumes stay), then run `./setup` as above:

```
docker rm -f clanker-learn
./setup
```

The volumes keep their names, `clanker-learn-data` and `clanker-learn-docker`, so the new container finds every project, conversation and the password. At each `docker compose up`, Compose warns that each volume "already exists but was not created by Docker Compose"; that is expected, and it uses them all the same. If the old install ran privileged on a machine that has sysbox, `./setup` now offers sysbox.

Such volumes are also left behind by `docker compose down -v` (`Volume … Skipped Volume was not created by Docker Compose`). To uninstall, remove them by name: `docker volume rm clanker-learn-data clanker-learn-docker`.

How it works: [System overview](../architecture/system.md)
