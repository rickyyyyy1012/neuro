# assets/sfx

Sound effects for the companion orb (Phase 2, Electron).

- `pop` and `blip` are **synthesized at runtime via WebAudio** in Phase 2; no files needed.
- `vine_boom` needs a **user-supplied** audio file (e.g. `vine_boom.mp3`) placed in this folder.
  It is not shipped with the repo.

The brain picks one of `none | pop | blip | vine_boom` per reply; `[sfx] enabled = false`
in `config.toml` mutes them all.
