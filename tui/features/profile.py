"""/profile: the running profile, what this session changed in it, and saving those changes (hoplon saves).

  /profile              the profile and its unsaved changes: skills, command sets, model and coding mode
  /profile save [NAME]  save them into ~/.config/hoplon/profiles/NAME.json, blessed at once (they are your own choices);
                        with a NAME, a new profile from this session, which then goes on as that profile
  /profile edit         the profile in your editor, then hoplon --bless in a popup, then its persona from your next
                        message on
  /profile reload       its persona from your next message on, after you edited and blessed it yourself

hoplon reports the profile whenever it changes: the header marks unsaved changes with *, the info panel lists them,
and quitting asks whether to save them first.
"""

import hashlib

from . import Feature


def digest(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


class Profile(Feature):
    name = "profile"
    commands = {"/profile": "the profile and its unsaved changes · /profile save [NAME] · /profile edit · "
                            "/profile reload"}
    needs = "profile"
    cant = "save profiles"
    events = ("profile",)
    actions = ("profile_edit",)

    def __init__(self):
        self.show = False          # the next profile reply answers /profile: note it

    def event(self, m, ev):
        c = self.core
        m.profile_state = {k: ev.get(k) for k in ("name", "path", "own", "changes")}
        changes = " ".join(c.clean(str(x)) for x in ev.get("changes") or [])
        if ev.get("saved"):
            m.note(f"saved and blessed {c.clean(ev['saved'])}: this session is profile {c.clean(ev['name'])}", c.D)
            if m.quit_after_save and not changes:
                m.quit = True
        elif "later" in ev:
            later = ", ".join(c.clean(str(x)) for x in ev["later"] or [])
            m.note("the profile's persona is used from your next message" +
                   (f"; {later} take effect in a new session" if later else ""), c.D)
        elif self.show:
            name = c.clean(ev["name"]) if ev.get("name") else None
            m.note((f"profile {name}" if name else "no profile is running") +
                   (f": unsaved {changes} (/profile save{'' if name else ' NAME'})" if changes else
                    ": no unsaved changes"), c.W if changes else c.D)
        self.show = False
        m.quit_after_save = False if not ev.get("saved") else m.quit_after_save

    def error(self, m, ev):
        if ev.get("code") == "profile":
            m.quit_after_save = False            # the save was refused: stay, and say why
        return False

    def command(self, m, cmd, arg):
        c, words = self.core, arg.split()
        st = m.profile_state or {}
        if not words:
            self.show = True
            m.send({"type": "profile"})
        elif words[0] == "save" and len(words) <= 2:
            m.send({"type": "profile", "save": True, **({"name": words[1]} if len(words) == 2 else {})})
        elif words == ["reload"]:
            m.send({"type": "profile", "reload": True})
        elif words == ["edit"]:
            if not st.get("name"):
                m.note("no profile is running: /profile save NAME makes one from this session", c.R)
            elif not st.get("own"):
                m.note(f"profile {c.clean(st['name'])} isn't in ~/.config/hoplon/profiles: /profile save gives you "
                       "your own copy, which you can then edit", c.R)
            elif (m.hello or {}).get("remote"):
                m.note("/profile edit works on this machine's profiles only, not in remote mode", c.R)
            else:
                m.actions.append(("profile_edit", st["path"]))
        else:
            m.note("usage: /profile, /profile save [NAME], /profile edit or /profile reload", c.R)

    def action(self, app, action):
        c, path, m = self.core, action[1], app.m
        before = digest(path)
        app.run_here(c.editor_argv(path))
        if digest(path) == before:
            m.note("the profile is unchanged", c.Q)
            return
        bless = m.feature("bless")
        if not bless:
            m.note(f"edited; bless it to use it: /bless {c.clean(path)}", c.W)
            return
        if bless.action(app, ("bless", path)) == 0:
            m.send({"type": "profile", "reload": True})


FEATURE = Profile
