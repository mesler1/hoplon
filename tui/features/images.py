"""/attach PATH: an image (PNG or JPEG) for your next message, for an endpoint that takes images. hoplon reads the
file, so in remote mode PATH is on the remote machine."""

from . import Feature


class Images(Feature):
    name = "images"
    commands = {"/attach": "PATH: an image (PNG or JPEG) for your next message; it goes as it is: hoplon can't mask "
                           "what is in it"}
    to_hoplon = ("/attach",)
    needs = "images"
    cant = "attach images: update it"
    events = ("image_attached",)

    def command(self, m, cmd, arg):
        if not arg:
            m.note("usage: /attach PATH (a PNG or JPEG image)", self.core.R)
        else:
            m.send({"type": "attach_image", "path": arg})

    def event(self, m, ev):
        clean = self.core.clean
        m.note(f"image {clean(str(ev.get('path', '')))} ({clean(str(ev.get('kind', '')))} {ev.get('width')}x"
               f"{ev.get('height')}, about {ev.get('tokens')} tokens) goes with your next message exactly as "
               "the file is, metadata included: hoplon can't mask what is in it",
               self.core.W)


FEATURE = Images
