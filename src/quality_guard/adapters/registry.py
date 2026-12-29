"""All adapters that a scan uses."""

from __future__ import annotations

from collections.abc import Mapping

from quality_guard.adapters.actionlint import Actionlint
from quality_guard.adapters.ast_grep import AstGrep
from quality_guard.adapters.base import Adapter
from quality_guard.adapters.biome import BiomeFormat
from quality_guard.adapters.clang import ClangFormat, ClangTidy
from quality_guard.adapters.clippy import Clippy
from quality_guard.adapters.djlint import Djlint, DjlintFormat
from quality_guard.adapters.fallow import Fallow
from quality_guard.adapters.hadolint import Hadolint
from quality_guard.adapters.html_validate import HtmlValidate
from quality_guard.adapters.jscpd import Jscpd
from quality_guard.adapters.kingfisher import Kingfisher
from quality_guard.adapters.oxlint import Oxlint
from quality_guard.adapters.ruff import Ruff, RuffFormat
from quality_guard.adapters.rumdl import Rumdl
from quality_guard.adapters.rustfmt import Rustfmt
from quality_guard.adapters.shellcheck import Shellcheck
from quality_guard.adapters.sqruff import Sqruff
from quality_guard.adapters.tach import Tach
from quality_guard.adapters.taplo import Taplo, TaploFormat
from quality_guard.adapters.trial_tools import BiomeHtml, Djangofmt, Droast, Ryl, Shuck
from quality_guard.adapters.trivy import Trivy
from quality_guard.adapters.tsc import Tsc
from quality_guard.adapters.ty import Ty
from quality_guard.adapters.typos import Typos
from quality_guard.adapters.vulture import Vulture
from quality_guard.adapters.yamllint import Yamllint
from quality_guard.adapters.zizmor import Zizmor

ADAPTERS: tuple[Adapter, ...] = (
    AstGrep(),
    Jscpd(),
    Kingfisher(),
    Trivy(),
    Rumdl(),
    Taplo(),
    TaploFormat(),
    Typos(),
    Yamllint(),
    Zizmor(),
    Actionlint(),
    Hadolint(),
    Shellcheck(),
    Ruff(),
    RuffFormat(),
    Ty(),
    Tach(),
    Vulture(),
    Oxlint(),
    BiomeFormat(),
    Fallow(),
    Tsc(),
    HtmlValidate(),
    Clippy(),
    Rustfmt(),
    ClangTidy(),
    ClangFormat(),
    Djlint(),
    DjlintFormat(),
    Sqruff(),
    Shuck(),
    Droast(),
    Ryl(),
    BiomeHtml(),
    Djangofmt(),
)

# A tool on trial, and the established tool it is compared with.
TRIALS: Mapping[str, str] = {
    "shuck": "shellcheck",
    "droast": "hadolint",
    "ryl": "yamllint",
    "biome-html": "html-validate",
    "djangofmt": "djlint-format",
}
