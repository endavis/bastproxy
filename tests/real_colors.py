"""The real colour functions of plugins/core/colors, for tests that fake the plugin APIs (#1138).

The colors plugin methods use no instance state, so a bare namespace stands in for ``self``
and the proxy need not load. A test that registers colour stand-ins uses these instead of
copying the conversion, so an assertion sees the bytes a client would get.
"""

import types

from bastproxy.plugins.core.colors.plugin._colors import ColorsPlugin

_SELF = types.SimpleNamespace()

CODE_TO_ANSICODE = "plugins.core.colors:colorcode.to.ansicode"


def colorcode_to_ansicode(text: str) -> str:
    """Convert ``@`` colour codes to ANSI escapes with the colors plugin's own function."""
    result: str = ColorsPlugin._api_colorcode_to_ansicode(_SELF, text)
    return result
