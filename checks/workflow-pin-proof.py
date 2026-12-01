#!/usr/bin/env python3
"""Draait build-and-publish.yml in een kleine nabootsing van de runner, tegen een lokale notift/build met twee commits.

De vraag (audit 17, bevinding 1): draait elke stap op precies de commit die GitHub voor de herbruikbare workflow
vastzette (job.workflow_sha), ook als de tag v1 intussen naar een andere commit wijst?

  A   de commit waarop GitHub de workflow vastzette (job.workflow_sha = A)
  B   een latere commit; de tag v1 wijst er al naar (verplaatst tussen de resolutie van GitHub en de job)

Elk script van de bouwlaag in A en B schrijft zijn letter in een merklog. Nagebootst: actions/checkout (een git-kloon
op de gegeven ref, een lege ref is de standaardbranch, zoals de action), download-artifact, build-push (alleen de
build-args vastleggen), en de stappen met klantcode. Echt: elke run-stap met de bouwlaag, in bash, met
https://github.com/notift/build.git via git insteadOf naar de lokale repo (ook voor git ls-remote).

  python3 -I workflow-pin-proof.py <workflow.yml> <werkmap>
Eindregel "N goed, M fout"; exit 0 alleen zonder fout. Geen netwerk, niets buiten de werkmap.
"""
import json
import os
import re
import shutil
import subprocess
import sys

import yaml

WF, WORK = sys.argv[1], os.path.abspath(sys.argv[2])
if WORK.startswith(("/tmp/", "/private/tmp/")):
    sys.exit("nooit in /tmp")
good = bad = 0


def ok(msg):
    global good
    good += 1
    print(f"  ok   {msg}")


def no(msg):
    global bad
    bad += 1
    print(f"  FOUT {msg}")


def git(*args, cwd=None, env=None):
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


FAKE_CHECK = r'''#!/usr/bin/env python3
import os, sys
open(os.environ["PROOF_MARKS"], "a").write("%s check_output %s\n" % ("{L}", " ".join(sys.argv[1:])))
if sys.argv[1:2] == ["--github-output"]:
    for k, v in dict(organisation="org_00001", project="prj_00001", module="mod_00001", plan="websites-1",
                     package="ghcr.io/notift/mod_00001", command="npm run build", output="dist", node="22", manager="npm").items():
        print("%s=%s" % (k, v))
'''
# De stap "De redirects van de site" (redirects per pad, sinds 9 november op main): schrijft de map en merkt de letter.
FAKE_REDIRECTS = r'''#!/usr/bin/env python3
import os, sys
open(os.environ["PROOF_MARKS"], "a").write("%s redirects %s\n" % ("{L}", " ".join(sys.argv[1:2])))
if sys.argv[1:2] == ["generate"]:
    open(sys.argv[3], "w").close()
'''
FAKE_NOTIFY = r'''#!/usr/bin/env python3
import os
open(os.environ["PROOF_MARKS"], "a").write("{L} notify WORKFLOW=%s\n" % os.environ.get("WORKFLOW", ""))
'''


def make_build_repo(root):
    """notift/build met commit A en B; v1 (geannoteerd) wijst naar B. Geeft (bare, A, B)."""
    src, bare = os.path.join(root, "build-src"), os.path.join(root, "notift-build.git")
    env = dict(os.environ, GIT_AUTHOR_NAME="p", GIT_AUTHOR_EMAIL="p@p", GIT_COMMITTER_NAME="p", GIT_COMMITTER_EMAIL="p@p")
    git("init", "-q", "-b", "main", src)
    shas = {}
    for letter in "AB":
        for rel, body in (("checks/check_output.py", FAKE_CHECK.replace("{L}", letter)),
                          ("checks/notify_deployment.py", FAKE_NOTIFY.replace("{L}", letter)),
                          ("checks/redirects.py", FAKE_REDIRECTS.replace("{L}", letter)),
                          ("base/site.Dockerfile", f"FROM scratch # {letter}\n"),
                          ("embed/forms.js", f"// {letter}\n"),
                          (".github/workflows/build-and-publish.yml", open(WF).read())):
            os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
            open(os.path.join(src, rel), "w").write(body)
        git("add", "-A", cwd=src, env=env)
        git("commit", "-q", "-m", letter, cwd=src, env=env)
        shas[letter] = git("rev-parse", "HEAD", cwd=src)
    git("tag", "-a", "v1", "-m", "v1", cwd=src, env=env)  # op B: verplaatst nadat GitHub A vastzette
    git("clone", "-q", "--bare", src, bare)
    return bare, shas["A"], shas["B"]


class StepFailed(Exception):
    pass


def evaluate(text, ctx):
    def one(m):
        node = ctx
        for part in m.group(1).strip().split("."):
            if not isinstance(node, dict) or part not in node:
                raise KeyError(f"onbekende expressie {m.group(1).strip()}")
            node = node[part]
        return str(node)
    return re.sub(r"\$\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}", one, text) if isinstance(text, str) else text


def run_scenario(name, workflow_sha, repository="notift/build", file_path=".github/workflows/build-and-publish.yml"):
    root = os.path.join(WORK, name)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    bare, A, B = make_build_repo(root)
    gitconfig = os.path.join(root, "gitconfig")
    with open(gitconfig, "w") as f:
        f.write(f'[url "file://{bare}"]\n\tinsteadOf = https://github.com/notift/build.git\n[protocol "file"]\n\tallow = always\n'
                '[advice]\n\tdetachedHead = false\n[init]\n\tdefaultBranch = main\n')
    marks = os.path.join(root, "marks.txt")
    open(marks, "w").close()
    wf = yaml.safe_load(open(WF))
    sha = {"A": A, "B": B, "": ""}[workflow_sha]
    base_env = dict(PATH=os.environ["PATH"], HOME=root, GIT_CONFIG_GLOBAL=gitconfig, GIT_CONFIG_NOSYSTEM="1", PROOF_MARKS=marks, LC_ALL="C")
    result = {"marks": [], "failed": None, "build_args": "", "A": A, "B": B, "outputs": {}}
    needs = {}
    for job_name in ("bouwen", "publiceren"):
        job = wf["jobs"][job_name]
        ws = os.path.join(root, "ws-" + job_name)
        temp = os.path.join(root, "temp-" + job_name)
        os.makedirs(ws)
        os.makedirs(temp)
        ctx = {
            "job": {"workflow_sha": sha, "workflow_repository": repository, "workflow_file_path": file_path},
            "runner": {"temp": temp},
            "inputs": {"manifest": "notift.json"},
            "secrets": {"NOTIFT_DEPLOY_SECRET": "", "GITHUB_TOKEN": "proof"},
            "github": {"repository": "notift/testsite", "repository_id": "9001", "ref": "refs/heads/main", "sha": "c" * 40,
                       "run_id": "77", "run_attempt": "1", "actor": "leon"},
            "steps": {},
            "needs": needs,
        }
        try:
            for step in job["steps"]:
                sid = step.get("id")
                outputs = {}
                uses = step.get("uses", "")
                with_ = {k: evaluate(v, ctx) for k, v in (step.get("with") or {}).items()}
                if uses.startswith("actions/checkout@"):
                    if "repository" not in with_:
                        open(os.path.join(ws, "notift.json"), "w").write("{}\n")
                    else:
                        repo = with_["repository"]
                        if repo not in ("notift/build", "evil/build"):
                            raise StepFailed(f"checkout: onbekende repo {repo}")
                        dest = os.path.join(ws, with_.get("path", "."))
                        env = dict(base_env)
                        git("clone", "-q", "--no-checkout", "https://github.com/notift/build.git", dest, env=env)
                        ref = with_.get("ref") or "main"  # lege ref: de standaardbranch, zoals actions/checkout
                        git("-C", dest, "fetch", "-q", "origin", ref, env=env)
                        git("-C", dest, "checkout", "-q", "--detach", "FETCH_HEAD", env=env)
                elif uses.startswith("actions/download-artifact@"):
                    os.makedirs(os.path.join(ws, ".notift-context/site"), exist_ok=True)
                    open(os.path.join(ws, ".notift-context/site/index.html"), "w").write("<html></html>\n")
                elif uses.startswith("docker/build-push-action@"):
                    result["build_args"] = with_.get("build-args", "")
                    outputs["digest"] = "sha256:" + "a" * 64
                elif uses:
                    pass  # setup-node, upload-artifact, login: geen bouwlaagcode
                elif step["name"] in ("Pakketten installeren",):
                    pass
                elif step["name"] == "Bouwen":
                    os.makedirs(os.path.join(ws, "dist"), exist_ok=True)
                    open(os.path.join(ws, "dist/index.html"), "w").write("klant\n")
                elif step["name"] == "Het buildnummer":
                    outputs["build"] = "20261019-1200-ccccccc"
                elif step["name"] == "Herkomst voor de volgende laag":
                    outputs.update(repository="notift/testsite", ref="refs/heads/main", commit="c" * 40, run_id="77", run_attempt="1")
                else:
                    env = dict(base_env, **{k: evaluate(v, ctx) for k, v in (step.get("env") or {}).items()})
                    out_file = os.path.join(root, "github_output")
                    open(out_file, "w").close()
                    env.update(GITHUB_OUTPUT=out_file, GITHUB_STEP_SUMMARY=os.path.join(root, "summary"), GITHUB_WORKSPACE=ws, RUNNER_TEMP=temp)
                    p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", evaluate(step["run"], ctx)],
                                       cwd=ws, env=env, capture_output=True, text=True)
                    if p.returncode != 0:
                        raise StepFailed(f"{job_name}/{step['name']}: {(p.stdout + p.stderr).strip()[-200:]}")
                    for line in open(out_file).read().splitlines():
                        if "=" in line:
                            k, v = line.split("=", 1)
                            outputs[k] = v
                if sid:
                    ctx["steps"][sid] = {"outputs": outputs}
            needs[job_name] = {"outputs": {k: evaluate(v, ctx) for k, v in (job.get("outputs") or {}).items()}}
        except StepFailed as e:
            result["failed"] = str(e)
            break
    result["marks"] = open(marks).read().splitlines()
    result["outputs"] = needs
    return result


def letters(marks):
    return sorted({m.split(" ", 1)[0] for m in marks})


print(f"== workflow-pin-proof: {WF}")
os.makedirs(WORK, exist_ok=True)

r = run_scenario("v1-verplaatst", "A")
print("   merklog:", "; ".join(r["marks"]) or "(leeg)", "| gestopt:", r["failed"] or "nee")
if r["failed"]:
    no(f"GitHub zette A vast, v1 wijst naar B: de run faalde onverwacht ({r['failed']})")
(ok if letters(r["marks"]) == ["A"] else no)(
    f"GitHub zette A vast, v1 wijst al naar B: alleen scripts uit A draaiden (gezien: {', '.join(letters(r['marks'])) or 'geen'})")
(ok if not any(m.startswith("B ") for m in r["marks"]) else no)("geen enkel script uit B draaide, ook niet in de publicatiejob")
(ok if "A notify WORKFLOW=" + r["A"] in r["marks"] else no)("de melding draait uit A en meldt A als bouwlaag (gelijk aan de claim job_workflow_sha)")
(ok if f"WORKFLOW=notift/build@{r['A']}" in r["build_args"] else no)("het image draagt A als bouwlaag (build-arg WORKFLOW)")
(ok if r["outputs"].get("publiceren", {}).get("outputs", {}).get("workflow") == r["A"] else no)("de uitvoer workflow van de herbruikbare workflow is A")
pub = [m for m in r["marks"] if " check_output .notift-context/site" in m]
(ok if pub == ["A check_output .notift-context/site notift.json"] else no)("de herkeuring in de publicatiejob draait uit A")

r = run_scenario("b-vastgezet", "B")
(ok if letters(r["marks"]) == ["B"] and "B notify WORKFLOW=" + r["B"] in r["marks"] else no)(
    "tegenproef van de nabootsing: zette GitHub B vast, dan draait B en meldt B (de database weigert B als het niet vrijgegeven is)")

r = run_scenario("leeg", "")
(ok if r["failed"] and "job.workflow_sha" in r["failed"] and r["marks"] == [] else no)(
    f"zonder job.workflow_sha: de job stopt voordat er een bouwlaagscript draait ({(r['failed'] or 'liep door')[:90]})")

r = run_scenario("andere-repo", "A", repository="evil/build")
(ok if r["failed"] and "niet uit notift/build" in r["failed"] and r["marks"] == [] else no)(
    "uit een andere repo dan notift/build: de job stopt voordat er een bouwlaagscript draait")

r = run_scenario("ander-bestand", "A", file_path=".github/workflows/eigen.yml")
(ok if r["failed"] and "onverwacht workflowbestand" in r["failed"] and r["marks"] == [] else no)(
    "een ander workflowbestand in notift/build: de job stopt voordat er een bouwlaagscript draait")

text = open(WF).read()
(ok if "ls-remote" not in text and "refs/tags/v1" not in text else no)("de workflow lost v1 nergens zelf op (geen ls-remote, geen refs/tags/v1)")
(ok if "needs.bouwen.outputs.workflow" not in text else no)("de publicatiejob neemt de bouwlaagversie niet over van job 1 (daar draaide klantcode)")
wfy = yaml.safe_load(text)
for jn in ("bouwen", "publiceren"):
    steps = wfy["jobs"][jn]["steps"]
    idx = [i for i, s in enumerate(steps) if (s.get("with") or {}).get("ref") == "${{ job.workflow_sha }}"
           and (s.get("with") or {}).get("repository") == "${{ job.workflow_repository }}"]
    first_use = min([i for i, s in enumerate(steps) if "BUILD_LAYER_DIR" in json.dumps(s.get("env") or {})] or [10**6])
    (ok if idx and idx[0] < first_use else no)(f"{jn}: actions/checkout met job.workflow_repository en job.workflow_sha voor elk gebruik van de bouwlaag")

print(f"\n  {good} goed, {bad} fout")
sys.exit(0 if bad == 0 else 1)
