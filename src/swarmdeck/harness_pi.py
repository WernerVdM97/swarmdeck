"""pi behind the interface of harness.py. pi has no background sessions, so all it can say is
where it has run: folders_pi.py."""
from . import folders_pi
from .harness import Harness


class Pi(Harness):
  source = "pi"

  def folders(self):
    return folders_pi.folders()


ADAPTER = Pi()
