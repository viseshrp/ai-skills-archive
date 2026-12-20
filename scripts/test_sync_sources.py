from pathlib import Path
import tempfile
import unittest

import sync_sources


class SkillBaseReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.skill = self.root / "skills/demo/SKILL.md"

    def write(self, relative, content="payload"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def related(self, content):
        self.write("skills/demo/SKILL.md", content)
        return set(sync_sources.collect_related_files(self.skill, self.root))

    def test_case_mismatched_local_token_does_not_alias_companion(self):
        self.write("skills/demo/docs/agents.md", "See `AGENTS.md` for project rules.")
        self.assertEqual(
            self.related("Read [agents](docs/agents.md)."),
            {"skills/demo/docs/agents.md"},
        )

    def test_directory_glob_requires_exact_path_case(self):
        self.write("skills/demo/references/helper.md")
        self.write("skills/demo/SKILL.md")
        self.assertEqual(
            sync_sources.expand_local_directory_glob(
                self.skill, self.root, "References/*"
            ),
            [],
        )
        self.assertEqual(
            sync_sources.expand_local_directory_glob(
                self.skill, self.root, "references/*"
            ),
            [self.root / "skills/demo/references/helper.md"],
        )

    def test_literal_skill_base_reference(self):
        self.write("skills/demo/references/workflow.md")
        self.assertEqual(
            self.related("Read $SKILLBASE/references/workflow.md."),
            {"skills/demo/references/workflow.md"},
        )

    def test_braced_skill_base_reference(self):
        self.write("skills/demo/references/workflow.md")
        self.assertEqual(
            self.related("Read '" + "$" + "{SKILLBASE}/references/workflow.md'."),
            {"skills/demo/references/workflow.md"},
        )

    def test_transitive_reference_keeps_original_skill_base(self):
        self.write(
            "skills/demo/references/workflow.md",
            "Read '$SKILLBASE/references/templates/output.md'.",
        )
        self.write("skills/demo/references/templates/output.md")
        self.assertEqual(
            self.related("Read '$SKILLBASE/references/workflow.md'."),
            {
                "skills/demo/references/workflow.md",
                "skills/demo/references/templates/output.md",
            },
        )

    def test_step_placeholder_preserves_processes_and_their_templates(self):
        self.write(
            "skills/demo/references/research/process.md",
            "Read '$SKILLBASE/references/research/template.md'.",
        )
        self.write("skills/demo/references/research/template.md")
        self.write("skills/demo/references/design/process.md")
        self.write("skills/demo/references/design/unrelated.md")
        self.write("skills/demo/unrelated.md")
        self.assertEqual(
            self.related("Read '$SKILLBASE/references/<step>/process.md'."),
            {
                "skills/demo/references/research/process.md",
                "skills/demo/references/research/template.md",
                "skills/demo/references/design/process.md",
            },
        )

    def test_named_subagent_placeholder(self):
        self.write("skills/demo/references/subagents/analyzer.md")
        self.write("skills/demo/references/subagents/locator.md")
        self.write("skills/demo/references/subagents/unrelated.txt")
        self.assertEqual(
            self.related("$SKILLBASE/references/subagents/SUBAGENT_NAME.md"),
            {
                "skills/demo/references/subagents/analyzer.md",
                "skills/demo/references/subagents/locator.md",
            },
        )

    def test_directory_glob_preserves_referenced_subtree(self):
        self.write("skills/demo/references/deep/guide.md")
        self.write("skills/demo/references/another.txt")
        self.assertEqual(
            self.related("Read '$SKILLBASE/references/*'."),
            {
                "skills/demo/references/deep/guide.md",
                "skills/demo/references/another.txt",
            },
        )

    def test_literal_uppercase_filename_is_not_a_placeholder(self):
        self.write("skills/demo/references/README.md")
        self.write("skills/demo/references/unrelated.md")
        self.assertEqual(
            self.related("$SKILLBASE/references/README.md"),
            {"skills/demo/references/README.md"},
        )

    def test_escape_outside_repository_is_rejected(self):
        outside = self.root.parent / (self.root.name + "-outside.md")
        outside.write_text("private")
        self.addCleanup(outside.unlink)
        self.assertEqual(
            self.related(f"$SKILLBASE/../../../{outside.name}"), set()
        )

    def test_git_metadata_is_rejected(self):
        self.write(".git/config")
        self.assertEqual(self.related("$SKILLBASE/../../.git/config"), set())

    def test_symlink_outside_repository_is_rejected(self):
        outside = self.root.parent / (self.root.name + "-outside.md")
        outside.write_text("private")
        self.addCleanup(outside.unlink)
        target = self.root / "skills/demo/references/escape.md"
        target.parent.mkdir(parents=True)
        target.symlink_to(outside)
        self.assertEqual(
            self.related("$SKILLBASE/references/escape.md"), set()
        )

    def test_ordinary_relative_links_still_work(self):
        self.write("skills/demo/references/workflow.md", "[output](output.md)")
        self.write("skills/demo/references/output.md")
        self.assertEqual(
            self.related("[workflow](references/workflow.md)"),
            {
                "skills/demo/references/workflow.md",
                "skills/demo/references/output.md",
            },
        )

    def test_module_relative_library_directory_is_preserved(self):
        self.write(
            "skills/demo/scripts/draw.mjs",
            "const HERE = dirname(fileURLToPath(import.meta.url));\n"
            "const LIB = join(HERE, '..', 'library');\n"
            "const load = name => readFileSync(join(LIB, name + '.json'));\n",
        )
        self.write("skills/demo/library/directions.json", "{}")
        self.write("skills/demo/library/nested/palettes.json", "{}")
        self.write("skills/demo/unrelated.md")
        self.assertEqual(
            self.related("Run `scripts/draw.mjs`."),
            {
                "skills/demo/scripts/draw.mjs",
                "skills/demo/library/directions.json",
                "skills/demo/library/nested/palettes.json",
            },
        )

    def test_module_relative_library_rejects_escape_and_dynamic_bases(self):
        outside = Path(self.temp.name + "-outside")
        outside.mkdir()
        self.addCleanup(outside.rmdir)
        payload = outside / "private.json"
        payload.write_text("{}")
        self.addCleanup(payload.unlink)
        self.write(
            "skills/demo/scripts/draw.mjs",
            "const HERE = dirname(fileURLToPath(import.meta.url));\n"
            f"const LIB = join(HERE, '../../../..', '{outside.name}');\n"
            "const OTHER = join(process.cwd(), 'library');\n",
        )
        self.write("skills/demo/scripts/library/unrelated.json", "{}")
        self.assertEqual(
            self.related("Run `scripts/draw.mjs`."),
            {"skills/demo/scripts/draw.mjs"},
        )

    def test_module_relative_library_rejects_symlink_escape(self):
        outside = Path(self.temp.name + "-outside")
        outside.mkdir()
        self.addCleanup(outside.rmdir)
        payload = outside / "private.json"
        payload.write_text("{}")
        self.addCleanup(payload.unlink)
        self.write(
            "skills/demo/scripts/draw.mjs",
            "const HERE = dirname(fileURLToPath(import.meta.url));\n"
            "const LIB = join(HERE, '..', 'library');\n",
        )
        (self.root / "skills/demo/library").symlink_to(outside, target_is_directory=True)
        self.assertEqual(
            self.related("Run `scripts/draw.mjs`."),
            {"skills/demo/scripts/draw.mjs"},
        )

    def test_linked_guide_names_package_tools_and_their_dependencies(self):
        self.write(
            "skills/demo/references/materials.md",
            "Run `node tools/paint.mjs` and open `tools/lab.html`.",
        )
        self.write("skills/demo/tools/paint.mjs", "import './lib/colour.js';")
        self.write("skills/demo/tools/lib/colour.js")
        self.write("skills/demo/tools/lab.html", '<script src="lab.js"></script>')
        self.write("skills/demo/tools/lab.js")
        self.write("skills/demo/tools/unused.mjs")
        self.write("tools/paint.mjs")
        self.assertEqual(
            self.related("[materials](references/materials.md)"),
            {
                "skills/demo/references/materials.md",
                "skills/demo/tools/paint.mjs",
                "skills/demo/tools/lib/colour.js",
                "skills/demo/tools/lab.html",
                "skills/demo/tools/lab.js",
            },
        )

    def test_skill_names_reference_modules_by_basename(self):
        self.write("skills/demo/references/10_start.md", "[guide](extra/guide.md)")
        self.write("skills/demo/references/extra/guide.md")
        self.write("skills/demo/references/20_finish.md")
        self.write("skills/demo/references/unused.md")
        self.assertEqual(
            self.related("| `10_start.md` | First |\n| `20_finish.md` | Last |"),
            {
                "skills/demo/references/10_start.md",
                "skills/demo/references/extra/guide.md",
                "skills/demo/references/20_finish.md",
            },
        )

    def test_reference_basename_respects_local_files_and_package_boundary(self):
        self.write("skills/demo/local.md", "Write `notes.md`.")
        self.write("skills/demo/references/local.md")
        self.write("skills/demo/references/notes.md")
        self.write("skills/demo/references/other.md")
        self.write("skills/demo/references/unquoted.md")
        outside = self.write("elsewhere/page.md")
        (self.skill.parent / "references/link.md").symlink_to(outside)
        self.assertEqual(
            self.related("Read `local.md`, `docs/other.md`, `link.md`, unquoted.md."),
            {"skills/demo/local.md"},
        )

    def test_module_url_loads_literal_example_directory_only(self):
        self.write(
            "skills/demo/check.mjs",
            "const folder = new URL('./example/', import.meta.url);\n"
            "const base = new URL('./', import.meta.url);\n"
            "const other = new URL('other/', document.baseURI);\n"
            "const escape = new URL('../../outside/', import.meta.url);\n"
            "const dynamic = new URL('other/' + id, import.meta.url);\n",
        )
        self.write("skills/demo/example/nested/icon.svg")
        self.write("skills/demo/other/ignore.svg")
        self.write("outside/ignore.svg")
        self.assertEqual(
            self.related("Run `check.mjs`."),
            {"skills/demo/check.mjs", "skills/demo/example/nested/icon.svg"},
        )

    def test_sentence_final_installer_keeps_its_presets(self):
        self.write("skills/demo/assets/README.md", "Files beside install.lua. Skip old.lua.bak")
        self.write("skills/demo/assets/install.lua", 'local files = {"effect.setting"}')
        self.write("skills/demo/assets/effect.setting")
        self.write("skills/demo/assets/old.lua")
        self.assertEqual(
            self.related("[installation](assets/README.md)"),
            {
                "skills/demo/assets/README.md",
                "skills/demo/assets/install.lua",
                "skills/demo/assets/effect.setting",
            },
        )

    def test_linked_guide_can_reference_skill_root_helpers(self):
        self.write("skills/demo/guides/run.md", "Run `scripts/check.mjs`.")
        self.write("skills/demo/scripts/check.mjs")
        self.assertEqual(
            self.related("Read [guide](guides/run.md)."),
            {"skills/demo/guides/run.md", "skills/demo/scripts/check.mjs"},
        )

    def test_repository_relative_reference_in_linked_guide(self):
        self.write(
            "skills/demo/guides/run.md",
            "Run `node skills/demo/scripts/check.mjs`.",
        )
        self.write("skills/demo/scripts/check.mjs")
        self.assertEqual(
            self.related("Read [guide](guides/run.md)."),
            {"skills/demo/guides/run.md", "skills/demo/scripts/check.mjs"},
        )

    def test_explicit_repository_file_list_preserves_recursive_companions(self):
        self.write(
            "rules/typescript/coding-style.md",
            "Extends [common](../common/coding-style.md).",
        )
        self.write("rules/typescript/patterns.md")
        self.write("rules/common/coding-style.md")
        self.write("rules/unrelated.md")
        self.assertEqual(
            self.related(
                "See `rules/typescript/coding-style.md` and "
                "`rules/typescript/patterns.md` in this repository, installed as "
                "`rules/ecc/typescript/coding-style.md`."
            ),
            {
                "rules/typescript/coding-style.md",
                "rules/typescript/patterns.md",
                "rules/common/coding-style.md",
            },
        )

    def test_explicit_repository_reference_in_linked_guide(self):
        self.write(
            "skills/demo/guides/run.md",
            "Read `rules/common/guide.md` in this repository.",
        )
        self.write("rules/common/guide.md")
        self.assertEqual(
            self.related("Read [guide](guides/run.md)."),
            {"skills/demo/guides/run.md", "rules/common/guide.md"},
        )

    def test_repository_declaration_does_not_reanchor_generic_inventories(self):
        self.write("AGENTS.md")
        self.write("rules/common/guide.md")
        self.write("rules/ecc/common/guide.md")
        self.assertEqual(
            self.related(
                "Read `AGENTS.md` in this repository. "
                "For the target project use `rules/common/guide.md`, installed as "
                "`rules/ecc/common/guide.md`."
            ),
            set(),
        )

    def test_repository_declaration_does_not_expand_whole_directories(self):
        self.write("rules/common/guide.md")
        self.assertEqual(
            self.related("Read `rules/` and `rules/*` in this repository."),
            set(),
        )

    def test_repository_declaration_rejects_escape_and_git_metadata(self):
        outside = self.root.parent / (self.root.name + "-outside.md")
        outside.write_text("private")
        self.addCleanup(outside.unlink)
        self.write(".git/private.md")
        self.write("rules/common/placeholder.md")
        (self.root / "rules/common/escape.md").symlink_to(outside)
        (self.root / "rules/common/secret.md").symlink_to(self.root / ".git/private.md")
        self.assertEqual(
            self.related(
                f"Read `../{outside.name}` in this repository.\n"
                "Read `.git/private.md` in this repository.\n"
                "Read `rules/common/escape.md` in this repository.\n"
                "Read `rules/common/secret.md` in this repository."
            ),
            set(),
        )

    def test_top_level_skill_preserves_shared_source_files(self):
        skill = self.write(
            "reviewer/SKILL.md",
            "Read `shared/references/consumer.md`. "
            "Validate using `scripts/provenance.py`.",
        )
        self.write("shared/references/consumer.md", "Read [common](../common.md).")
        self.write("shared/common.md")
        self.write("scripts/provenance.py", "from helper import check\n")
        self.write("scripts/helper.py")
        self.write("scripts/unrelated.py")
        self.assertEqual(
            set(sync_sources.collect_related_files(skill, self.root)),
            {
                "shared/references/consumer.md",
                "shared/common.md",
                "scripts/provenance.py",
                "scripts/helper.py",
            },
        )

    def test_top_level_skill_does_not_reanchor_globs_or_project_inventories(self):
        skill = self.write(
            "reviewer/SKILL.md",
            "Create `docs/roadmap.md` and `src/client.py`; inspect `scripts/*`.",
        )
        self.write("docs/roadmap.md")
        self.write("src/client.py")
        self.write("scripts/unrelated.py")
        self.assertEqual(set(sync_sources.collect_related_files(skill, self.root)), set())

    def test_nested_skill_does_not_assume_root_shared_directories(self):
        self.write("shared/guide.md")
        self.write("scripts/provenance.py")
        self.assertEqual(
            self.related("Read `shared/guide.md` and `scripts/provenance.py`."),
            set(),
        )

    def test_top_level_shared_reference_rejects_git_symlink(self):
        skill = self.write("reviewer/SKILL.md", "Read `shared/secret.md`.")
        private = self.write(".git/private.md")
        self.write("shared/placeholder.md")
        (self.root / "shared/secret.md").symlink_to(private)
        self.assertEqual(set(sync_sources.collect_related_files(skill, self.root)), set())

    def test_markdown_directory_link_preserves_examples(self):
        self.write("skills/demo/references/examples/README.md", "Read [case](case.md).")
        self.write("skills/demo/references/examples/case.md")
        self.write("skills/demo/unrelated.md")
        self.assertEqual(
            self.related("Follow [examples](references/examples/)."),
            {
                "skills/demo/references/examples/README.md",
                "skills/demo/references/examples/case.md",
            },
        )

    def test_link_to_sibling_application_does_not_mirror_its_tree(self):
        self.write("engine/runtime.go")
        self.write("engine/runtime_test.go")
        self.assertEqual(
            self.related("See the [application](../../engine/)."), set()
        )

    def test_explicit_inline_directory_preserves_module_helpers(self):
        self.write("skills/demo/scripts/__main__.py", "from .cli import main")
        self.write("skills/demo/scripts/cli.py")
        self.write("skills/demo/unrelated.md")
        self.assertEqual(
            self.related("The module lives in `scripts/`."),
            {"skills/demo/scripts/__main__.py", "skills/demo/scripts/cli.py"},
        )

    def test_linked_extensionless_script_preserves_imports(self):
        self.write("skills/demo/scripts/runner", "#!/usr/bin/env bun\nimport './cli.ts';")
        self.write("skills/demo/scripts/cli.ts", "import '../bootstrap.ts';")
        self.write("skills/demo/bootstrap.ts")
        self.assertEqual(
            self.related("Run `scripts/runner`."),
            {
                "skills/demo/scripts/runner",
                "skills/demo/scripts/cli.ts",
                "skills/demo/bootstrap.ts",
            },
        )

    def test_linked_guide_directory_glob_is_recursive(self):
        self.write("skills/demo/guides/run.md", "Use `scripts/*`.")
        self.write("skills/demo/scripts/deep/check.mjs")
        self.assertEqual(
            self.related("Read [guide](guides/run.md)."),
            {"skills/demo/guides/run.md", "skills/demo/scripts/deep/check.mjs"},
        )

    def test_linked_guide_declares_inline_example_directories(self):
        self.write("skills/demo/guide.md", "Copy `build/examples/` and `run/examples/`.")
        self.write("skills/demo/build/examples/ci.yml", "Read `../../notes.md`.")
        self.write("skills/demo/run/examples/local/job.yaml")
        self.write("skills/demo/notes.md")
        self.write("skills/demo/build/unrelated.md")
        self.assertEqual(
            self.related("Read [guide](guide.md)."),
            {
                "skills/demo/guide.md",
                "skills/demo/build/examples/ci.yml",
                "skills/demo/run/examples/local/job.yaml",
                "skills/demo/notes.md",
            },
        )

    def test_linked_guide_examples_stay_inside_package(self):
        self.write("skills/demo/guide.md", "See `../examples/`, `other/examples/` and `docs/`.")
        self.write("skills/examples/outside.md")
        self.write("skills/demo/docs/unrelated.md")
        (self.root / "skills/demo/other").symlink_to(self.root / "skills", target_is_directory=True)
        self.assertEqual(self.related("Read `guide.md`."), {"skills/demo/guide.md"})

    def test_root_and_git_directories_are_not_expanded(self):
        self.write("unrelated.md")
        self.write(".git/private")
        self.assertEqual(self.related("Read [root](../../) and `.git/`."), set())

    def test_nearest_local_file_wins_over_skill_and_repo_fallbacks(self):
        self.write("skills/demo/guides/run.md", "Read `references/guide.md`.")
        self.write("skills/demo/guides/references/guide.md")
        self.write("skills/demo/references/guide.md")
        self.write("references/guide.md")
        self.assertEqual(
            self.related("Read [guide](guides/run.md)."),
            {
                "skills/demo/guides/run.md",
                "skills/demo/guides/references/guide.md",
            },
        )

    def test_inline_directory_does_not_include_git_metadata(self):
        self.write("skills/demo/scripts/check.py")
        self.write("skills/demo/scripts/.git/config")
        self.assertEqual(
            self.related("Read `scripts/`."), {"skills/demo/scripts/check.py"}
        )

    def test_generic_directory_examples_do_not_import_repo_configuration(self):
        self.write(".claude/owner.md")
        self.write("scripts/unrelated.py")
        self.assertEqual(self.related("Examples: `.claude/` and `scripts/`."), set())

    def test_generic_skill_glob_is_not_source_root_anchored(self):
        self.write("skills/another/SKILL.md")
        self.assertEqual(self.related("Classify `skills/*` in the target project."), set())

    def test_parent_relative_reference_keeps_containing_file_anchor(self):
        self.write("skills/demo/guides/run.md", "Read `../../owner.md`.")
        self.write("owner.md")
        self.assertEqual(
            self.related("Read [guide](guides/run.md)."),
            {"skills/demo/guides/run.md"},
        )

    def test_bun_module_directory_preserves_declared_lockfile(self):
        self.write(
            "skills/demo/scripts/bootstrap.ts",
            'const scriptsDirectory = import.meta.dir;\n'
            'readFileSync(join(scriptsDirectory, "bun.lock"));\n',
        )
        self.write("skills/demo/scripts/bun.lock", "{}")
        self.assertEqual(
            self.related("Run `scripts/bootstrap.ts`."),
            {"skills/demo/scripts/bootstrap.ts", "skills/demo/scripts/bun.lock"},
        )

    def test_python_sibling_imports_are_followed_recursively_without_execution(self):
        self.write(
            "skills/demo/scripts/check.py",
            "raise RuntimeError('must not execute')\nimport helper as local\n",
        )
        self.write("skills/demo/scripts/helper.py", "from final_helper import VALUE\n")
        self.write("skills/demo/scripts/final_helper.py", "VALUE = 1\n")
        self.write("skills/demo/scripts/unrelated.py")
        self.assertEqual(
            self.related("Run `scripts/check.py`."),
            {
                "skills/demo/scripts/check.py",
                "skills/demo/scripts/helper.py",
                "skills/demo/scripts/final_helper.py",
            },
        )

    def test_python_package_and_relative_imports_preserve_initializers(self):
        self.write("skills/demo/scripts/check.py", "from pkg.tools import run\n")
        self.write("skills/demo/scripts/pkg/__init__.py", "")
        self.write("skills/demo/scripts/pkg/tools.py", "from . import detail\n")
        self.write("skills/demo/scripts/pkg/detail.py", "from ..shared import VALUE\n")
        self.write("skills/demo/scripts/shared.py", "VALUE = 1\n")
        self.assertEqual(
            self.related("Run `scripts/check.py`."),
            {
                "skills/demo/scripts/check.py",
                "skills/demo/scripts/pkg/__init__.py",
                "skills/demo/scripts/pkg/tools.py",
                "skills/demo/scripts/pkg/detail.py",
                "skills/demo/scripts/shared.py",
            },
        )

    def test_python_from_package_imports_local_submodule(self):
        self.write("skills/demo/scripts/check.py", "from pkg import worker as local\n")
        self.write("skills/demo/scripts/pkg/__init__.py", "")
        self.write("skills/demo/scripts/pkg/worker.py", "")
        self.write("skills/demo/scripts/pkg/unrelated.py", "")
        self.assertEqual(
            self.related("Run `scripts/check.py`."),
            {
                "skills/demo/scripts/check.py",
                "skills/demo/scripts/pkg/__init__.py",
                "skills/demo/scripts/pkg/worker.py",
            },
        )

    def test_extensionless_python_shebang_preserves_local_import(self):
        self.write(
            "skills/demo/scripts/runner",
            "#!/usr/bin/env python3\nfrom helper import main\n",
        )
        self.write("skills/demo/scripts/helper.py", "")
        self.assertEqual(
            self.related("Run `scripts/runner`."),
            {"skills/demo/scripts/runner", "skills/demo/scripts/helper.py"},
        )

    def test_python_imports_do_not_use_source_root_or_dynamic_fallbacks(self):
        self.write(
            "skills/demo/scripts/check.py",
            "import owner\nimport importlib\nimportlib.import_module('hidden')\n",
        )
        self.write("owner.py", "")
        self.write("skills/demo/scripts/hidden.py", "")
        self.assertEqual(
            self.related("Run `scripts/check.py`."), {"skills/demo/scripts/check.py"}
        )

    def test_python_import_rejects_symlink_escape_and_git_metadata(self):
        outside = self.root.parent / (self.root.name + "-outside.py")
        outside.write_text("private")
        self.addCleanup(outside.unlink)
        self.write(".git/private.py", "private")
        self.write("skills/demo/scripts/check.py", "import escaped\nimport secret\n")
        (self.root / "skills/demo/scripts/escaped.py").symlink_to(outside)
        (self.root / "skills/demo/scripts/secret.py").symlink_to(self.root / ".git/private.py")
        self.assertEqual(
            self.related("Run `scripts/check.py`."), {"skills/demo/scripts/check.py"}
        )

    def test_python_syntax_error_keeps_ordinary_file_references(self):
        self.write("skills/demo/scripts/check.py", "not python (\n# Read notes.md\n")
        self.write("skills/demo/scripts/notes.md")
        self.assertEqual(
            self.related("Run `scripts/check.py`."),
            {"skills/demo/scripts/check.py", "skills/demo/scripts/notes.md"},
        )


class CompanionDirTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def write(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("payload")

    def collect(self, *companion_dirs):
        source = {"companion_dirs": list(companion_dirs)}
        return sync_sources.collect_companion_dir_files(source, self.root)

    def test_registered_directory_is_preserved_recursively(self):
        self.write("skills/demo/guides/css/layout.md")
        self.write("skills/demo/guides/forms.md")
        self.write("skills/other/notes.md")
        self.assertEqual(
            self.collect("skills/demo/guides"),
            {
                Path("skills/demo/guides/css/layout.md"),
                Path("skills/demo/guides/forms.md"),
            },
        )

    def test_source_without_companion_dirs_adds_nothing(self):
        self.write("skills/demo/guides/forms.md")
        self.assertEqual(
            sync_sources.collect_companion_dir_files({}, self.root), set()
        )

    def test_unsafe_or_missing_directory_is_rejected(self):
        self.write("skills/demo/guides/forms.md")
        for unsafe in ("../outside", "/etc", ".git/hooks", "skills/missing", ""):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                self.collect(unsafe)

    def test_symlinked_directory_is_rejected(self):
        self.write("real/forms.md")
        (self.root / "linked").symlink_to(self.root / "real")
        with self.assertRaises(ValueError):
            self.collect("linked")


class SkillDiscoveryTests(unittest.TestCase):
    FRONTMATTER = "---\nname: demo\ndescription: Demo skill.\n---\n\nBody\n"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def write(self, relative, content=FRONTMATTER):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def discover(self):
        return [
            path.relative_to(self.root).as_posix()
            for path in sync_sources.discover_skill_files(self.root)
        ]

    def test_skill_file_name_matches_in_any_case(self):
        self.write("skills/upper/SKILL.md")
        self.write("pkg/skill.md")
        self.write("pkg/notes.md")
        self.assertEqual(self.discover(), ["pkg/skill.md", "skills/upper/SKILL.md"])

    def test_host_variants_beside_skill_file_are_skills(self):
        self.write("pkg/skill.md")
        self.write("pkg/skill-codex.md")
        self.write("pkg/skill-notes.md", "No frontmatter here.\n")
        self.assertEqual(self.discover(), ["pkg/skill-codex.md", "pkg/skill.md"])

    def test_variant_named_file_without_sibling_skill_is_ignored(self):
        self.write("commands/skill-create.md")
        self.assertEqual(self.discover(), [])

    def test_git_metadata_is_ignored(self):
        self.write(".git/modules/x/SKILL.md")
        self.assertEqual(self.discover(), [])

    def test_package_placeholder_keeps_matching_package_files(self):
        self.write(
            "skills/demo/SKILL.md",
            self.FRONTMATTER + "Open the steps at `playbooks/<title>.md`.\n",
        )
        self.write("skills/demo/playbooks/ship.md", "Run `scripts/watch/run`.\n")
        self.write("skills/demo/playbooks/notes.txt", "not matched\n")
        self.write("skills/demo/scripts/watch/run", "#!/bin/sh\n")
        self.write("skills/other/playbooks/ship.md", "other package\n")
        self.assertEqual(
            sync_sources.collect_related_files(
                self.root / "skills/demo/SKILL.md", self.root
            ),
            [
                "skills/demo/playbooks/ship.md",
                "skills/demo/scripts/watch/run",
            ],
        )


if __name__ == "__main__":
    unittest.main()
