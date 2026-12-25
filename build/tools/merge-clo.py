#!/usr/bin/env python3
#
# SPDX-FileCopyrightText: Paranoid Android
# SPDX-License-Identifier: Apache-2.0
#

"""
Merge script for AOSPA

 The source directory; this is automatically two folder up because the script
 is located in vendor/aospa/build/tools. Other ROMs will need to change this. The logic is
 as follows:

 1. Get the absolute path of the script with os.path.realpath in case there is a symlink
    This script may be symlinked by a manifest so we need to account for that
 2. Get the folder containing the script with dirname
 3. Move into the folder that is three folders above that one and print it

"""

import argparse
import copy
import datetime
import getpass
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser
import xml.etree.ElementTree as Et


BASE_URL = "https://git.codelinaro.org/clo/la/"
WORKING_DIR = "{0}/../../../..".format(os.path.dirname(os.path.realpath(__file__)))
MANIFEST_NAME = "aospa.xml"
# Manifests whose <remove-project> replaces CLO projects with org forks
OVERRIDE_MANIFESTS = ("aospa.xml", "forks.xml")
# Vendor release line that goes with this source (vendor.xml / wlan.xml)
VENDOR_LINE = "LA.VENDOR.15.4.0.r1"
REPOS_TO_MERGE = {}
REPOS_RESULTS = {"Successes": [], "Failures": []}


# useful helpers
def nice_error():
    """ Errors out in a non-ugly way. """
    print("Invalid repo, are you sure this repo is on the tag you're merging?")


def list_default_repos(is_system):
    """ Gathers all repos from split system.xml and vendor.xml """
    default_repos = {}
    if is_system:
        with open(
            "{0}/.repo/manifests/system.xml".format(WORKING_DIR)
        ) as system_manifest:
            system_root = Et.parse(system_manifest).getroot()
            for child in system_root:
                path = child.get("path")
                if path:
                    default_repos[path] = child.get("name")
    else:
        with open(
            "{0}/.repo/manifests/vendor.xml".format(WORKING_DIR)
        ) as vendor_manifest:
            vendor_root = Et.parse(vendor_manifest).getroot()
            for child in vendor_root:
                path = child.get("path")
                if path:
                    default_repos[path] = child.get("name")
    return default_repos


def read_custom_manifest(default_repos):
    """ Finds all repos that need to be merged """
    print("Finding repos to merge...")
    with open("{0}/.repo/manifests/{1}".format(WORKING_DIR, MANIFEST_NAME)) as manifest:
        root = Et.parse(manifest).getroot()
        removed_repos = []
        project_repos = []
        reversed_default = {value: key for key, value in default_repos.items()}
        for repo in root:
            if repo.tag == "remove-project":
                removed_repos.append(repo.get("name"))
            else:
                if repo.get("remote") == "aospa":
                    project_repos.append(repo.get("path"))

        for repo in removed_repos:
            if repo in reversed_default:
                if reversed_default[repo] in project_repos:
                    REPOS_TO_MERGE[reversed_default[repo]] = repo


def force_sync(repo_lst):
    """ Syncs the repos that will be merged, by path: forks are known to repo by their
    fork name (e.g. android_art), not by the CLO name in system.xml """
    print("Syncing repos")
    jobs = str(min(os.cpu_count() or 4, 16))
    args = ["repo", "sync", "-c", "--force-sync", "--no-tags", "-j", jobs, "-q"] + list(repo_lst)
    result = subprocess.run(args, cwd=WORKING_DIR, check=False)
    if result.returncode:
        print("Warning: repo sync failed for some repos; merging the current checkouts")


def merge(repo_lst, branch):
    """ Merges the necessary repos and lists if a repo succeeds or fails """
    failures = []
    successes = []
    for repo in repo_lst:
        print("Merging " + repo)
        os.chdir("{0}/{1}".format(WORKING_DIR, repo))
        before = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        pull = subprocess.run(["git", "pull", "--no-edit", "--no-rebase",
                               "{}{}".format(BASE_URL, repo_lst[repo]), branch],
                              capture_output=True, text=True)
        if pull.returncode:
            print("\n".join(x.strip() for x in (pull.stdout, pull.stderr) if x.strip()))
            failures.append(repo)
            continue
        # Merged when the tag is now in HEAD's history and HEAD moved (merge or fast-forward)
        after = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        contains = subprocess.run(["git", "merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD"],
                                  capture_output=True).returncode == 0
        if contains and after != before:
            successes.append(repo)
        elif not contains:
            print("Tag not in HEAD after pull")
            failures.append(repo)

    REPOS_RESULTS["Successes"] += successes
    REPOS_RESULTS["Failures"] += failures


SYSTEM_MANIFEST_REPO = "la/system/manifest"
VENDOR_MANIFEST_REPO = "la/vendor/manifest"
WLAN_MANIFEST_REPO = "techpack/wlan/manifest"
SHA_RE = re.compile(r"[0-9a-f]{40,64}")


def git_out(cwd, *args, check=True):
    """ Runs git and returns stdout; raises with stderr on failure """
    res = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
    if check and res.returncode:
        raise RuntimeError("git {}: {}".format(args[0], (res.stderr or res.stdout).strip()))
    return res.stdout


def fetch_clo_manifest(tag, url=None):
    """ Fetches the CLO release manifest for a tag. Returns its projects by path and the tags of
    the other manifests it goes with (<refs>), e.g. {"techpack/wlan/manifest": "AU_TECHPACK_WLAN..."} """
    url = url or BASE_URL + SYSTEM_MANIFEST_REPO + ".git"
    with tempfile.TemporaryDirectory(prefix="clo-manifest-") as tmp:
        git_out(tmp, "init", "-q")
        print("Fetching {} from {}".format(tag, url))
        git_out(tmp, "fetch", "-q", "--depth", "1", "--no-tags", url,
                "refs/tags/{0}:refs/tags/{0}".format(tag))
        files = git_out(tmp, "ls-tree", "--name-only", tag).split()
        xmls = [f for f in files if f.endswith(".xml")]
        # CLO keeps one <tag>.xml per release; fall back to default.xml or a lone xml
        for candidate in (tag + ".xml", "default.xml"):
            if candidate in xmls:
                chosen = candidate
                break
        else:
            if len(xmls) != 1:
                raise RuntimeError("Could not pick a manifest in {}: {}".format(tag, ", ".join(files)))
            chosen = xmls[0]
        print("Using {} from {}".format(chosen, tag))

        projects = {}
        defaults = {}
        refs = {}

        def walk(name, seen=()):
            if name in seen:
                raise RuntimeError("Include loop in CLO manifest: " + name)
            root = Et.fromstring(git_out(tmp, "show", "{}:{}".format(tag, name)))
            default = root.find("default")
            if default is not None:
                defaults.update(default.attrib)
            for node in root:
                if node.tag == "include":
                    walk(node.get("name"), seen + (name,))
                elif node.tag == "project":
                    path = node.get("path", node.get("name"))
                    projects[path] = node
                elif node.tag == "refs":
                    refs.update({image.get("project"): image.get("tag") for image in node.iter("image")})

        walk(chosen)

    result = {}
    for path, node in projects.items():
        revision = node.get("revision", defaults.get("revision", ""))
        upstream = node.get("upstream") or (revision if not SHA_RE.fullmatch(revision) else None)
        result[path] = dict(name=node.get("name"), revision=revision, upstream=upstream, node=node)
    return result, refs


def tag_family(tag):
    """ Regex matching every build of the same release line, e.g. LA.QSSI.15.0.r1-*-qssi.0 """
    match = re.search(r"-(\d{3,})-", tag)
    if not match:
        return None
    return re.compile(re.escape(tag[:match.start()]) + r"-(\d+)-" + re.escape(tag[match.end():]) + "$")


def newest_tag(tag, url=None):
    """ Newest tag of the same family published in the CLO manifest repo (or None) """
    family = tag_family(tag)
    if not family:
        return None
    url = url or BASE_URL + SYSTEM_MANIFEST_REPO + ".git"
    out = git_out(WORKING_DIR, "ls-remote", "--tags", "--refs", url)
    builds = []
    for line in out.splitlines():
        name = line.split("refs/tags/", 1)[-1]
        match = family.match(name)
        if match:
            builds.append((int(match.group(1)), name))
    return max(builds)[1] if builds else None


def newest_vendor_tag(line, url=None):
    """ Newest tag of a vendor line such as LA.VENDOR.15.4.0.r1 (or None). The suffix is not part
    of the line: ".0" and ".QSSI16.0" tags of the same build carry the same hashes """
    url = url or BASE_URL + VENDOR_MANIFEST_REPO + ".git"
    out = git_out(WORKING_DIR, "ls-remote", "--tags", "--refs", url, "refs/tags/{}-*".format(line))
    builds = []
    for ref in out.splitlines():
        name = ref.split("refs/tags/", 1)[-1]
        match = re.match(re.escape(line) + r"-(\d+)-", name)
        if match:
            builds.append((int(match.group(1)), "QSSI" not in name, name))
    return max(builds)[2] if builds else None


def resolve_vendor_tag(tag, use_latest, url=None):
    """ Turns a vendor line into its newest tag; a full tag is kept unless use_latest """
    line, _, build = tag.partition("-")
    latest = newest_vendor_tag(line, url)
    if not latest:
        raise RuntimeError("No {}-* tag found in the CLO vendor manifest".format(line))
    if not build:
        print("Newest vendor tag of {}: {}".format(line, latest))
        return latest
    number = re.match(r"\d+", build)
    if number and int(latest.split("-")[1]) > int(number.group()):
        if use_latest:
            print("Using newest vendor tag: {} (asked {})".format(latest, tag))
            return latest
        print("Note: newer vendor tag available: {} (use --latest to take it)".format(latest))
    return tag


def set_attr(tag_text, attr, value):
    """ Sets an XML attribute inside a single opening tag, keeping the formatting """
    pattern = r"\b{}\s*=\s*([\"']).*?\1".format(attr)
    if re.search(pattern, tag_text):
        return re.sub(pattern, '{}="{}"'.format(attr, value), tag_text, count=1)
    return re.sub(r"\s*(/?)>$", lambda m: ' {}="{}"{}>'.format(attr, value, m.group(1)), tag_text, count=1)


def project_block(node, remote):
    """ Serializes a CLO project (with its linkfile/copyfile children) for our manifest """
    node = copy.deepcopy(node)
    node.set("remote", remote)
    attrs = ["remote", "name", "path", "revision", "upstream", "groups"]
    attrs += [a for a in node.attrib if a not in attrs]
    head = "<project " + " ".join('{}="{}"'.format(a, node.get(a)) for a in attrs if node.get(a) is not None)
    if not len(node):
        return "  " + head + "/>"
    children = ["    " + Et.tostring(child, encoding="unicode").strip() for child in node]
    return "\n".join(["  " + head + ">"] + children + ["  </project>"])


def manifest_checkouts(args):
    """ Manifest checkouts to update: <source>/manifest (if it is a git repo) and .repo/manifests.
    The first one is where the manifest gets pushed from. """
    dirs = []
    own = os.path.join(WORKING_DIR, args.manifest_dir)
    if os.path.exists(os.path.join(own, ".git")):
        dirs.append(own)
    repo_dir = os.path.join(WORKING_DIR, ".repo", "manifests")
    if os.path.realpath(repo_dir) not in [os.path.realpath(d) for d in dirs]:
        dirs.append(repo_dir)
    return dirs


def short_dir(directory):
    """ Path relative to the source root, for messages """
    return os.path.relpath(directory, WORKING_DIR)


def removed_projects(manifests, files=OVERRIDE_MANIFESTS):
    """ Names and paths dropped by <remove-project> in the given manifests of a checkout """
    names, paths = set(), set()
    for name in files:
        path = os.path.join(manifests, name)
        if not os.path.isfile(path):
            continue
        for node in Et.parse(path).getroot().iter("remove-project"):
            if node.get("name"):
                names.add(node.get("name"))
            if node.get("path"):
                paths.add(node.get("path"))
    return names, paths


# Since 2026 the bulletins live in a folder per year; older ones keep the flat path
BULLETIN_URLS = (
    "https://source.android.com/docs/security/bulletin/{year}/{month}-01?hl=en",
    "https://source.android.com/docs/security/bulletin/{month}-01?hl=en",
)
# Android CVEs listed without an AOSP link (since 2026 AOSP gets source only in Q2/Q4)
UNLINKED = {}
SPL_FILE_RE = re.compile(r"flag_values/([^/]+)/RELEASE_PLATFORM_SECURITY_PATCH\.textproto")
SPL_VALUE_RE = re.compile(r'string_value:\s*"(\d{4}-\d{2}-\d{2})"')
# Bulletin repo name -> name used in system.xml, when they differ
BULLETIN_ALIASES = {"platform/build": "platform/build_repo"}
# Repos that moved in newer Android versions: bulletin name -> older name still used in system.xml
BULLETIN_FALLBACKS = {"platform/packages/modules/Nfc": "platform/packages/apps/Nfc"}


class BulletinParser(HTMLParser):
    """ Collects every <table> of a bulletin page as rows of (text, links) cells """

    def __init__(self):
        super().__init__()
        self.tables, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.row = []
            self.tables[-1].append(self.row)
        elif tag in ("td", "th") and self.row is not None:
            self.cell = {"text": "", "links": [], "header": tag == "th"}
            self.row.append(self.cell)
        elif tag == "a" and self.cell is not None:
            href = dict(attrs).get("href")
            if href:
                self.cell["links"].append(href)

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.cell = None
        elif tag == "tr":
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell["text"] += data


def download_bulletin(month, url_template):
    """ Returns (url, html) of a monthly bulletin, trying the yearly and the flat paths """
    import urllib.error
    templates = [url_template] if url_template else list(BULLETIN_URLS)
    tried = []
    for template in templates:
        url = template.format(month=month, year=month[:4])
        request = urllib.request.Request(url, headers={"User-Agent": "merge-clo"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return url, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            tried.append(url)
    raise RuntimeError("bulletin {} not found (404): {}".format(month, ", ".join(tried)))


def fetch_bulletin(month, android_version, url_template):
    """ Returns {repo: set(CVEs)} of the AOSP fixes in a monthly bulletin that
    list android_version under 'Updated AOSP versions' """
    url, html = download_bulletin(month, url_template)
    parser = BulletinParser()
    parser.feed(html)
    affected, tables, cve_tables = {}, 0, 0
    for table in parser.tables:
        if not table:
            continue
        header = [" ".join(c["text"].split()) for c in table[0]]
        if header and header[0] == "CVE":
            cve_tables += 1
        if "Updated AOSP versions" not in header:
            continue  # kernel / vendor tables have no AOSP repo to merge
        tables += 1
        versions_col = header.index("Updated AOSP versions")
        refs_col = header.index("References") if "References" in header else 1
        for row in table[1:]:
            if len(row) < len(header) or row[0]["header"]:
                continue
            versions = [v.strip() for v in row[versions_col]["text"].split(",")]
            if android_version not in versions:
                continue
            cve = row[0]["text"].strip()
            linked = False
            for link in row[refs_col]["links"]:
                match = re.search(r"android\.googlesource\.com/(.+?)/\+/", link)
                if match:
                    repo = BULLETIN_ALIASES.get(match.group(1), match.group(1))
                    affected.setdefault(repo, set()).add(cve)
                    linked = True
            if not linked:
                UNLINKED.setdefault(month, set()).add(cve)
    if not tables:
        if "Android Security Bulletin" not in html:
            raise RuntimeError("{} is not a security bulletin page".format(url))
        if cve_tables == 0 and not UNLINKED.get(month):
            # Months like 2025-10 publish no CVE at all: nothing to merge, not an error
            print("  no AOSP fixes listed in this bulletin")
            return affected
        if not any(("CVE" in " ".join(c["text"] for c in table[0])) and
                   ("Subcomponent" in " ".join(c["text"] for c in table[0])) for table in parser.tables if table):
            raise RuntimeError("CVE tables in {} have no 'Updated AOSP versions' column (page layout changed?)".format(url))
        print("  only kernel/vendor CVEs in this bulletin (no AOSP repo)")
    if UNLINKED.get(month):
        print("  {} Android {} CVE(s) without AOSP link yet: repo unknown, covered by 'CLO update'".format(
            len(UNLINKED[month]), android_version))
    return affected


def read_spl(text):
    match = SPL_VALUE_RE.search(text)
    return match.group(1) if match else None


def tag_spl(tag):
    """ Security patch level declared by platform/build/release at a CLO tag """
    url = BASE_URL + "platform/build/release.git"
    with tempfile.TemporaryDirectory(prefix="clo-release-") as tmp:
        git_out(tmp, "init", "-q")
        git_out(tmp, "fetch", "-q", "--depth", "1", "--no-tags", url,
                "refs/tags/{0}:refs/tags/{0}".format(tag))
        levels = {}
        for path in git_out(tmp, "ls-tree", "-r", "--name-only", tag).split():
            match = SPL_FILE_RE.fullmatch(path)
            if match:
                level = read_spl(git_out(tmp, "show", "{}:{}".format(tag, path)))
                if level:
                    levels[match.group(1)] = level
    if not levels:
        raise RuntimeError("no RELEASE_PLATFORM_SECURITY_PATCH in build/release at " + tag)
    return levels


def local_spl():
    """ Security patch level of the build/release checkout in this source (or None) """
    base = os.path.join(WORKING_DIR, "build", "release", "flag_values")
    levels = []
    if os.path.isdir(base):
        for release in os.listdir(base):
            path = os.path.join(base, release, "RELEASE_PLATFORM_SECURITY_PATCH.textproto")
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as spl_file:
                    level = read_spl(spl_file.read())
                if level:
                    levels.append(level)
    return max(levels) if levels else None


def bulletin_months(old, new, limit=24):
    """ YYYY-MM of every bulletin after the old SPL month up to the new one """
    year, month = map(int, new[:7].split("-"))
    months = []
    while len(months) < limit:
        current = "{:04d}-{:02d}".format(year, month)
        if old and current <= old[:7]:
            break
        months.append(current)
        if not old:
            break
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return sorted(months)


def org_forks():
    """ {path: CLO name} of the system.xml projects replaced via aospa.xml / forks.xml """
    manifests = os.path.join(WORKING_DIR, ".repo", "manifests")
    names, paths = removed_projects(manifests)
    forks = {}
    for node in Et.parse(os.path.join(manifests, "system.xml")).getroot().iter("project"):
        path = node.get("path", node.get("name"))
        if node.get("name") in names or path in paths:
            forks[path] = node.get("name")
    return forks


SELECTION_REPORT = {}


def fork_origins():
    """ {path: (manifest file, fork name, remote)} of the projects that replace CLO ones;
    forks.xml wins over aospa.xml for the same path, like repo does """
    manifests = os.path.join(WORKING_DIR, ".repo", "manifests")
    origins = {}
    for name in OVERRIDE_MANIFESTS:
        path = os.path.join(manifests, name)
        if not os.path.isfile(path):
            continue
        for node in Et.parse(path).getroot().iter("project"):
            if node.get("path"):
                origins[node.get("path")] = (name, node.get("name"), node.get("remote", ""))
    return origins


def clo_paths():
    """ {CLO name: path} from system.xml """
    path = os.path.join(WORKING_DIR, ".repo", "manifests", "system.xml")
    return {n.get("name"): n.get("path", n.get("name")) for n in Et.parse(path).getroot().iter("project")}


def print_selection_report(dry_run=False):
    """ Final summary of the repos picked from the bulletin: CLO and org forks.
    Printed and saved to <source>/merge-repos.txt """
    if "tag" not in SELECTION_REPORT:
        return  # --repos / --all-forks: no bulletin selection to report
    lines = []
    out = lines.append
    report = SELECTION_REPORT
    failures = set(REPOS_RESULTS.get("Failures", []))
    successes = set(REPOS_RESULTS.get("Successes", []))
    origins = fork_origins()
    out("\n========== Selected repos ({}, SPL {}) ==========".format(report["tag"], report["spl"]))
    out("Bulletins: {}".format(", ".join(report["months"]) or "none new"))
    unlinked = sum(len(v) for v in UNLINKED.values())
    if unlinked:
        out("CVEs without AOSP link (repo unknown): {} — {}".format(
            unlinked, ", ".join("{} ({})".format(m, len(v)) for m, v in sorted(UNLINKED.items()))))

    out("\nCLO (Linaro) — fixed by the system.xml hash update ({}):".format(len(report["clo"])))
    for path, count in report["clo"]:
        out("  {:45} {:3} CVE  {}".format(path, count, "hash updated" if report["manifest"] else "hash will be updated" if dry_run else "hash NOT updated"))
    if not report["clo"]:
        out("  none")

    for name, (vendor_tag, paths) in report.get("vendor", {}).items():
        out("\n{} — {} ({}):".format(name, vendor_tag, len(paths)))
        for path in paths:
            out("  {:45}          {}".format(path, "hash will be updated" if dry_run else "hash updated"))
        if not paths:
            out("  no hash changed")

    if report.get("missing"):
        out("\nIn the bulletin but not in system.xml (nothing to update, check by hand) ({}):".format(len(report["missing"])))
        for repo, count in report["missing"]:
            out("  {:45} {:3} CVE".format(repo, count))
    out("\nOrg forks (aospa.xml / forks.xml) — merged with {} ({}):".format(report["tag"], len(report["forks"])))
    for path, count in report["forks"]:
        source, fork, remote = origins.get(path, ("?", "?", "?"))
        state = "failed" if path in failures else "merged" if path in successes else "up to date" if report["merged"] else "not merged"
        why = report["reasons"].get(path, "?")
        out("  {:45} {:20} {:10} {} ({}, {})".format(path, why, state, fork, remote, source))
    if not report["forks"]:
        out("  none")
    for path, why in sorted(report["problems"].items()):
        out("  {:45} {:20} {:10} {}".format(path, "?", "CHECK", why))
    out("\nNot selected: {} fork(s) {}".format(
        report["skipped"], "outside the bulletin" if report["bulletin_only"] else "that already contain the tag"))
    out("Reasons: 'N CVE' = in the security bulletin; 'CLO update' = CLO changed the repo in this tag; "
        "'SPL' = security patch level")
    text = "\n".join(lines).lstrip("\n") + "\n"
    print("\n" + text, end="")
    if dry_run:
        return
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    path = os.path.join(WORKING_DIR, "merge-repos.txt")
    try:
        with open(path, "w", encoding="utf-8") as report_file:
            report_file.write("# merge-clo.py — {}\n\n{}".format(stamp, text))
        print("Report saved to {}".format(os.path.normpath(path)))
    except OSError as error:
        print("Could not write {}: {}".format(path, error))


def clo_pending(forks, tag, jobs):
    """ Forks whose checkout does not contain the CLO tag yet, i.e. CLO changed them.
    Same result as AOSPA merging every fork: a merge commit only appears in these.
    Returns {path: reason}: 'new', 'new (shallow checkout)' or a problem description. """
    from concurrent.futures import ThreadPoolExecutor

    def check(item):
        path, name = item
        repo = os.path.join(WORKING_DIR, path)
        if not os.path.exists(os.path.join(repo, ".git")):
            return path, "not synced"
        fetch = subprocess.run(["git", "-C", repo, "fetch", "-q", "--no-tags", BASE_URL + name,
                                "refs/tags/" + tag], capture_output=True, text=True)
        if fetch.returncode:
            if "couldn't find remote ref" in fetch.stderr:
                return path, None  # tag not published for this project
            return path, "fetch failed: " + (fetch.stderr.strip().splitlines() or ["?"])[-1]
        target = git_out(repo, "rev-parse", "FETCH_HEAD", check=False).strip()
        if subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", target, "HEAD"],
                          capture_output=True).returncode == 0:
            return path, None
        # The new tag must descend from the last CLO tag merged here, so it carries all
        # the changes of the tags in between; otherwise CLO rewrote or switched lines.
        previous = git_out(repo, "log", "-1", "--merges", "--format=%P%x09%s",
                           "--grep=^Merge tag 'LA\\.QSSI", "HEAD", check=False).strip()
        if previous:
            parents, subject = previous.split("\t", 1)
            parents = parents.split()
            old_tag = re.search(r"'([^']+)'", subject)
            old_tag = old_tag.group(1) if old_tag else "previous tag"
            if len(parents) > 1 and subprocess.run(
                    ["git", "-C", repo, "merge-base", "--is-ancestor", parents[1], target],
                    capture_output=True).returncode == 1:
                return path, "{} is NOT an ancestor of {}: CLO history diverged, merge by hand".format(old_tag, tag)
        shallow = git_out(repo, "rev-parse", "--is-shallow-repository", check=False).strip() == "true"
        return path, "new (shallow checkout)" if shallow else "new"

    print("Checking which forks already contain {} ({} forks)...".format(tag, len(forks)))
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return {path: reason for path, reason in pool.map(check, sorted(forks.items())) if reason}


def bulletin_selection(tag, args):
    """ Picks the org forks touched by the security bulletin(s) this tag brings in """
    match = re.match(r"LA\.QSSI\.(\d+)\.", tag)
    if not match:
        raise RuntimeError("cannot tell the Android version from " + tag)
    android_version = match.group(1)
    levels = tag_spl(tag)
    new = max(levels.values())
    old = local_spl()
    print("\nSecurity patch level: {} at {} ({})".format(
        new, tag, ", ".join("{} {}".format(k, v) for k, v in sorted(levels.items()))))
    print("Security patch level in build/release now: {}".format(old or "unknown"))
    months = bulletin_months(old, new)
    if old and old >= new:
        print("build/release is already at {}; no new bulletin to apply".format(old))
        months = []

    affected = {}
    for month in months:
        print("Reading Android Security Bulletin {} (Android {})".format(month, android_version))
        for repo, cves in fetch_bulletin(month, android_version, args.bulletin_url).items():
            affected.setdefault(repo, set()).update(cves)

    forks = org_forks()
    selected = {path: name for path, name in forks.items() if name in affected}
    # Bulletin repos missing from system.xml: try the old name, else report them apart
    names_in_system = set(clo_paths())
    for repo in [r for r in affected if r not in names_in_system]:
        old_name = BULLETIN_FALLBACKS.get(repo)
        if old_name in names_in_system:
            affected.setdefault(old_name, set()).update(affected.pop(repo))
    missing = sorted(repo for repo in affected if repo not in names_in_system)
    clo_fixed = sorted(repo for repo in affected if repo not in forks.values() and repo not in missing)
    # CLO also changes forks outside the bulletin (build id, features, fixes): AOSPA merges those too
    pending = {} if args.bulletin_only else clo_pending(forks, tag, args.jobs)
    problems = {path: why for path, why in pending.items() if not why.startswith("new")}
    for path, why in pending.items():
        if why.startswith("new"):
            selected[path] = forks[path]
    reasons = {}
    for path, name in selected.items():
        parts = []
        if name in affected:
            parts.append("{} CVE".format(len(affected[name])))
        if pending.get(path, "").startswith("new"):
            parts.append("CLO update")
        reasons[path] = " + ".join(parts) or "SPL"
    for path in sorted(selected):
        print("  fork    {:45} {}".format(path, reasons[path]))
    for path, why in sorted(problems.items()):
        print("  WARNING {:45} {}".format(path, why))
    for repo in clo_fixed:
        print("  CLO     {:45} {} CVE (fixed by the system.xml hash update)".format(repo, len(affected[repo])))
    if "build/release" in forks and "build/release" not in selected and months:
        selected["build/release"] = forks["build/release"]
        reasons["build/release"] = "SPL"
        print("  fork    {:45} security patch level".format("build/release"))
    skipped = len(forks) - len(selected) - len(problems)
    print("  {} other fork(s) {}: not merged (use --all-forks to merge them too)".format(
        skipped, "not in the bulletin" if args.bulletin_only else "already contain the tag"))

    paths = clo_paths()
    SELECTION_REPORT.update(
        tag=tag, spl=new, months=months, skipped=skipped, manifest=False, merged=False,
        reasons=reasons, problems=problems, bulletin_only=args.bulletin_only,
        clo=[(paths.get(repo, repo), len(affected[repo])) for repo in clo_fixed],
        missing=[(repo, len(affected[repo])) for repo in missing],
        forks=[(path, None) for path in sorted(selected)])
    args.commit_body = "Security patch level: {}\nBulletins: {}".format(
        new, ", ".join(months) if months else "none new")
    return selected


def plan_manifest(manifests, filename, clo, tag, args, verbose):
    """ Computes the updated XML for one checkout without writing anything """
    target = os.path.join(manifests, filename)
    if not os.path.isfile(target):
        raise RuntimeError("{} not found".format(os.path.join(short_dir(manifests), filename)))
    with open(target, encoding="utf-8") as manifest_file:
        current = manifest_file.read()
    # A previous interrupted run can leave the file modified: start from HEAD
    # and accept the worktree only if it is exactly what this tag produces.
    dirty = bool(git_out(manifests, "status", "--porcelain", "--", filename).strip())
    original = git_out(manifests, "show", "HEAD:" + filename) if dirty else current

    text = original
    updated, mismatched, local_paths, remotes, overridden = [], [], set(), {}, []
    # Most of vendor.xml/wlan.xml is dropped by obsolete.xml: those are not cloned either
    removers = OVERRIDE_MANIFESTS if filename == "system.xml" else OVERRIDE_MANIFESTS + ("obsolete.xml",)
    removed_names, removed_paths = removed_projects(manifests, removers)
    # Walk opening <project> tags right-to-left so earlier offsets stay valid
    for match in reversed(list(re.finditer(r"<project\b[^>]*>", original, re.S))):
        opening = match.group()
        closed = opening if opening.rstrip().endswith("/>") else opening + "</project>"
        attrs = Et.fromstring(closed).attrib
        path = attrs.get("path", attrs.get("name"))
        local_paths.add(path)
        remotes[attrs.get("remote", "")] = remotes.get(attrs.get("remote", ""), 0) + 1
        # Projects replaced by an org fork are not cloned from CLO: keep their hash as is
        if attrs.get("name") in removed_names or path in removed_paths:
            overridden.append(path)
            continue
        if path not in clo:
            continue
        if clo[path]["name"] != attrs.get("name"):
            mismatched.append("{} (local {}, CLO {})".format(path, attrs.get("name"), clo[path]["name"]))
            continue
        new = set_attr(opening, "revision", clo[path]["revision"])
        if clo[path]["upstream"]:
            new = set_attr(new, "upstream", clo[path]["upstream"])
        if new != opening:
            text = text[:match.start()] + new + text[match.end():]
            updated.append(path)

    added = sorted(set(clo) - local_paths)
    # Never drop a project that aospa.xml/forks.xml still removes: repo sync would fail
    removed = sorted(local_paths - set(clo) - set(overridden))

    if args.sync_projects and (added or removed):
        remote = max(remotes, key=remotes.get) if remotes else "clo-la"
        for path in removed:
            block = re.compile(
                r"^[ \t]*<project\b(?=[^>]*\bpath=\"{0}\")[^>]*?(?:/>|>.*?</project>)[ \t]*\n?".format(re.escape(path)),
                re.M | re.S)
            text, count = block.subn("", text, count=1)
            if not count:
                raise RuntimeError("Could not remove " + path)
        if added:
            insertion = "\n".join(project_block(clo[path]["node"], remote) for path in added) + "\n"
            idx = text.rindex("</manifest>")
            text = text[:idx] + insertion + text[idx:]

    plan = dict(dir=manifests, filename=filename, target=target, current=current, original=original,
                text=text, dirty=dirty, updated=sorted(updated))
    if not verbose:
        return plan
    print("\n{}/{}: {} project(s) to update to {}".format(short_dir(manifests), filename, len(updated), tag))
    for path in sorted(updated):
        print("  update  " + path)
    for path in added:
        print("  {}     {}".format("add" if args.sync_projects else "new in CLO (use --sync-projects)", path))
    for path in removed:
        print("  {}  {}".format("remove" if args.sync_projects else "gone from CLO (use --sync-projects)", path))
    for item in mismatched:
        print("  name mismatch, left untouched: " + item)
    # Only the hashes are updated: tell when CLO also moved a file that the manifest links
    links = {node.get("path", node.get("name")): node for node in Et.fromstring(original).iter("project")}
    for path in sorted(updated):
        if sorted(tuple(sorted(c.attrib.items())) for c in links[path]) != \
                sorted(tuple(sorted(c.attrib.items())) for c in clo[path]["node"]):
            print("  CHECK   {}: linkfile/copyfile changed in CLO, update it by hand".format(path))
    if overridden:
        print("  skipped {} project(s) {} {}".format(
            len(overridden), "replaced by forks in" if filename == "system.xml" else "with <remove-project> in",
            "/".join(removers)))
        if args.verbose:
            for path in sorted(overridden):
                print("  fork    " + path)

    # aospa.xml removing a project that no longer exists breaks repo sync
    if args.sync_projects and removed:
        with open(os.path.join(manifests, MANIFEST_NAME), encoding="utf-8") as aospa:
            aospa_root = Et.parse(aospa).getroot()
        gone = {p for p in removed}
        local_names = {m.group(1): m.group(2) for m in re.finditer(
            r'<project\b(?=[^>]*\bname="([^"]+)")(?=[^>]*\bpath="([^"]+)")', original)}
        for node in aospa_root.findall("remove-project"):
            path = local_names.get(node.get("name")) or node.get("path")
            if path in gone and node.get("optional") != "true":
                print("  WARNING: {} still has <remove-project name=\"{}\">; drop it or add optional=\"true\"".format(
                    MANIFEST_NAME, node.get("name")))

    return plan


def commit_manifest(kind, tag, files, body, args):
    """ Writes one update, files = {xml name: (tag, CLO projects)}, and commits it in
    <source>/manifest and, when needed, in .repo/manifests.
    Returns {xml name: updated paths} """
    repo_dir = os.path.realpath(os.path.join(WORKING_DIR, ".repo", "manifests"))
    plans = [plan_manifest(directory, filename, clo, clo_tag, args, verbose=(i == 0))
             for i, directory in enumerate(manifest_checkouts(args))
             for filename, (clo_tag, clo) in files.items()]
    updated = {plan["filename"]: plan["updated"] for plan in plans[:len(files)]}

    for plan in plans:
        if plan["dirty"] and plan["current"] != plan["text"]:
            raise RuntimeError("{}/{} has local changes that are not this update; commit or discard them first".format(
                short_dir(plan["dir"]), plan["filename"]))
        Et.fromstring(plan["text"])

    pending = [plan for plan in plans if plan["text"] != plan["original"]]
    for plan in plans:
        if plan not in pending:
            print("{}/{} is already at {}".format(short_dir(plan["dir"]), plan["filename"], files[plan["filename"]][0]))
    if args.dry_run:
        for plan in pending:
            print("Dry run: {}/{} not written".format(short_dir(plan["dir"]), plan["filename"]))
        return updated
    if not pending:
        return updated

    # .repo/manifests first: repo validates the whole manifest before anything is committed
    pending.sort(key=lambda plan: os.path.realpath(plan["dir"]) != repo_dir)
    in_repo = [plan for plan in pending if os.path.realpath(plan["dir"]) == repo_dir]
    written = []
    try:
        for plan in pending:
            if plan["current"] != plan["text"]:
                with open(plan["target"], "w", encoding="utf-8") as manifest_file:
                    manifest_file.write(plan["text"])
            written.append(plan)
            if in_repo and plan is in_repo[-1]:
                check = subprocess.run(["repo", "manifest", "-o", os.devnull], cwd=WORKING_DIR,
                                       capture_output=True, text=True)
                if check.returncode:
                    raise RuntimeError("repo rejected the new manifest:\n" + check.stderr.strip())
    except (RuntimeError, OSError):
        for plan in written:
            with open(plan["target"], "w", encoding="utf-8") as manifest_file:
                manifest_file.write(plan["original"])
        print("Restored " + ", ".join("{}/{}".format(short_dir(p["dir"]), p["filename"]) for p in written))
        raise

    message = "{}: Update to {}".format(kind, tag)
    for directory in dict.fromkeys(plan["dir"] for plan in pending):
        names = [plan["filename"] for plan in pending if plan["dir"] == directory]
        git_out(directory, "add", "--", *names)
        git_out(directory, "commit", "-q", "-m", message, *(["-m", body] if body else []), "--", *names)
        print("Committed in {}: {}".format(short_dir(directory), message))
    return updated


def merge_manifest(system_tag, vendor_tag, args):
    """ Updates system.xml to a CLO QSSI tag and vendor.xml/wlan.xml to a CLO vendor tag, one
    commit each. Either tag can be None """
    # Everything is fetched before the first commit: a network failure changes nothing
    updates = []
    if system_tag:
        clo, _ = fetch_clo_manifest(system_tag, args.manifest_url)
        updates.append(("system", system_tag, {"system.xml": (system_tag, clo)}, getattr(args, "commit_body", None)))
    if vendor_tag:
        # --manifest-url belongs to the tag given in the command line
        url = None if system_tag else args.manifest_url
        clo, refs = fetch_clo_manifest(vendor_tag, url or BASE_URL + VENDOR_MANIFEST_REPO + ".git")
        paired = refs.get(SYSTEM_MANIFEST_REPO, "")
        if system_tag and paired and system_tag.split("-")[0].upper() not in paired.upper():
            print("WARNING: {} was released for {}, not for {}; pick another line with --vendor-tag "
                  "or skip it with --no-vendor".format(vendor_tag, paired, system_tag))
        files = {"vendor.xml": (vendor_tag, clo)}
        # wlan.xml comes from a tech pack of its own; the vendor release says which tag
        wlan_tag = refs.get(WLAN_MANIFEST_REPO)
        if not os.path.isfile(os.path.join(WORKING_DIR, ".repo", "manifests", "wlan.xml")):
            wlan_tag = None
        elif not wlan_tag:
            print("{} does not name a WLAN tag, wlan.xml is left as is".format(vendor_tag))
        if wlan_tag:
            clo, _ = fetch_clo_manifest(wlan_tag, BASE_URL + WLAN_MANIFEST_REPO + ".git")
            files["wlan.xml"] = (wlan_tag, clo)
        updates.append(("vendor", vendor_tag, files, "WLAN: " + wlan_tag if wlan_tag else None))

    for kind, tag, files, body in updates:
        updated = commit_manifest(kind, tag, files, body, args)
        if kind == "vendor":
            SELECTION_REPORT["vendor"] = {name: (files[name][0], paths) for name, paths in updated.items()}


def repo_project_targets():
    """ {path: (git remote, branch)} of every project in the effective manifest """
    with tempfile.TemporaryDirectory(prefix="merge-clo-") as tmp:
        out = os.path.join(tmp, "m.xml")
        if subprocess.run(["repo", "manifest", "-o", out], cwd=WORKING_DIR,
                          capture_output=True).returncode:
            return {}
        root = Et.parse(out).getroot()
    default = root.find("default")
    defaults = default.attrib if default is not None else {}
    remotes = {r.get("name"): r for r in root.findall("remote")}
    targets = {}
    # The last entry wins, as with repo's remove-project + re-add (e.g. forks.xml over aospa.xml)
    for node in root.findall("project"):
        remote = node.get("remote", defaults.get("remote"))
        meta = remotes.get(remote)
        revision = node.get("revision") or (meta.get("revision") if meta is not None else None) \
            or defaults.get("revision", "")
        if SHA_RE.fullmatch(revision or ""):
            revision = node.get("upstream") or defaults.get("upstream", "")
        if revision.startswith("refs/heads/"):
            revision = revision[len("refs/heads/"):]
        if revision.startswith("refs/"):
            revision = ""
        alias = meta.get("alias", remote) if meta is not None else remote
        targets[node.get("path", node.get("name"))] = (alias, revision or None)
    return targets


def repo_project_target(manifests):
    """ (remote, branch) of a checkout managed by repo (detached HEAD), from the effective manifest """
    rel = os.path.relpath(os.path.realpath(manifests), os.path.realpath(WORKING_DIR))
    return repo_project_targets().get(rel, (None, None))


def manifest_target(manifests, args):
    """ Returns (remote, branch) the manifest checkout publishes to, e.g. (origin, vauxite) """
    where = short_dir(manifests)
    local = git_out(manifests, "symbolic-ref", "-q", "--short", "HEAD", check=False).strip()
    remote = branch = None
    if local:
        remote = git_out(manifests, "config", "--get", "branch.{}.remote".format(local), check=False).strip() or None
        merge_ref = git_out(manifests, "config", "--get", "branch.{}.merge".format(local), check=False).strip()
        branch = merge_ref.replace("refs/heads/", "", 1) or None
    else:
        # Detached HEAD: a project synced by repo; its manifest entry says where it lives
        remote, branch = repo_project_target(manifests)
    remotes = git_out(manifests, "remote", check=False).split()
    if not remote and len(remotes) == 1:
        remote = remotes[0]
    remote = remote or ("origin" if "origin" in remotes else None)
    branch = args.manifest_branch or branch
    if not remote:
        raise RuntimeError("{} has no remote to push to".format(where))
    if not branch:
        raise RuntimeError("{} push branch unknown; pass --manifest-branch (e.g. vauxite)".format(where))
    return remote, branch


def offer_manifest_push(args):
    """ After the merge finished, asks whether to push the manifest checkout """
    dirs = manifest_checkouts(args)
    manifests = dirs[0]
    where = short_dir(manifests)
    if REPOS_RESULTS.get("Failures"):
        print("\nManifest push skipped: fix the failed repos, then run again with --manifest-only to push.")
        return
    remote, target = manifest_target(manifests, args)
    tracking = "refs/remotes/{}/{}".format(remote, target)
    # Refresh the remote state so we neither push stale history nor miss new upstream commits
    git_out(manifests, "fetch", "-q", "--no-tags", remote,
            "+refs/heads/{}:{}".format(target, tracking), check=False)
    have_remote = not subprocess.run(["git", "-C", manifests, "rev-parse", "-q", "--verify", tracking],
                                     capture_output=True).returncode
    pending = git_out(manifests, "log", "--oneline", tracking + "..HEAD").splitlines() if have_remote else ["(new branch)"]
    if not pending:
        print("\nManifest already published on {} {}".format(remote, target))
        return
    if have_remote and int(git_out(manifests, "rev-list", "--count", "HEAD.." + tracking).strip() or 0):
        fix = "repo sync" if where.startswith(".repo") else "git -C {} pull --rebase".format(where)
        print("\n{}/{} has commits that {} doesn't; run '{}' and then --manifest-only to push.".format(
            remote, target, where, fix))
        return

    print("\nCommits in {} not yet on {} {}:".format(where, remote, target))
    for line in pending:
        print("  " + line)
    if not sys.stdin.isatty():
        print("Not interactive; run again with --manifest-only in a terminal to push.")
        return
    answer = input("Push {} to {} {}? [y/N] ".format(where, remote, target)).strip().lower()
    if answer not in ("y", "yes", "s", "sim"):
        print("Manifest not pushed.")
        return
    print("Pushing {} to {} {}".format(where, remote, target))
    git_out(manifests, "push", remote, "HEAD:refs/heads/{}".format(target))
    git_out(manifests, "update-ref", tracking, "HEAD")
    # Let .repo/manifests see the published branch too; repo sync then drops its duplicate commit
    for other in dirs[1:]:
        git_out(other, "fetch", "-q", "--no-tags", check=False)
    print("Manifest pushed.")


# Share of the bar (from, to) that each step of "git push" takes
PUSH_PHASES = {
    "Counting objects": (0, 5),
    "Compressing objects": (5, 30),
    "Writing objects": (30, 90),
    "Resolving deltas": (90, 99),
}
PUSH_PROGRESS_RE = re.compile(
    r"(?:remote: )?([A-Z][a-z]+ [a-z]+):\s+(?:(\d+)% \(\d+/\d+\)(?:, ([^,]+ \| [^,]+))?|(\d+))")
SIZE_UNITS = {"bytes": 1, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30}
# Hands the login typed once to git through the environment: never in the URL,
# in the command line or on disk
PUSH_HELPER = ('!f() { test "$1" = get && printf "username=%s\\npassword=%s\\n" '
               '"$MERGE_CLO_USER" "$MERGE_CLO_PASSWORD"; }; f')


def clock(seconds):
    """ Elapsed time as MM:SS or H:MM:SS """
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return "{}:{:02d}:{:02d}".format(hours, minutes, seconds) if hours else "{:02d}:{:02d}".format(minutes, seconds)


def draw_push(percent, elapsed, text, final=False):
    """ Redraws the progress line of the repo being pushed """
    if not sys.stdout.isatty():
        if final:
            print("  {}  {}".format(clock(elapsed), text), flush=True)
        return
    full, empty = "█░" if "utf" in (sys.stdout.encoding or "").lower() else "#-"
    size = 24
    done = size * percent // 100
    line = "  {}{} {:3d}%  {}  {}".format(full * done, empty * (size - done), percent, clock(elapsed), text)
    columns = shutil.get_terminal_size().columns - 1
    sys.stdout.write("\r\033[K" + line[:columns] + ("\n" if final else ""))
    sys.stdout.flush()


def report_forks(tag):
    """ Paths of the forks marked as merged or failed in merge-repos.txt """
    report = os.path.join(WORKING_DIR, "merge-repos.txt")
    if not os.path.isfile(report):
        raise RuntimeError("merge-repos.txt not found in the source root; run the merge first or use --repos")
    with open(report, encoding="utf-8") as report_file:
        lines = report_file.read().splitlines()
    paths, inside, found = [], False, None
    for line in lines:
        header = re.match(r"=+ Selected repos \(([^,]+),", line)
        if header:
            found = header.group(1)
        elif line.startswith("Org forks"):
            inside = True
        elif line.startswith("Not selected"):
            inside = False
        elif inside and re.search(r" (merged|failed) ", line):
            paths.append(line.split()[0])
    if tag and found and tag != found:
        raise RuntimeError("merge-repos.txt is from {}, not {}".format(found, tag))
    print("Forks from merge-repos.txt ({})".format(found or "unknown tag"))
    return paths


def push_repo(repo, remote, branch, login):
    """ Pushes HEAD of one repo (normal push, never force) showing a progress bar.
    Returns (state, detail) with state 'pushed', 'up to date', 'login' or 'failed' """
    env = dict(os.environ, LC_ALL="C", GIT_TERMINAL_PROMPT="0")  # the output is parsed in English
    command = ["git", "-C", repo]
    if login:
        env.update(MERGE_CLO_USER=login["user"], MERGE_CLO_PASSWORD=login["password"])
        command += ["-c", "credential.helper=", "-c", "credential.{}.helper={}".format(login["url"], PUSH_HELPER)]
    command += ["push", "--progress", "--porcelain", remote, "HEAD:refs/heads/" + branch]

    started = time.monotonic()
    percent, text, pending, messages, status = 0, "Starting", "", [], None
    # git reports the upload in objects, so one big file would freeze the bar:
    # measure what is going to be sent and follow the bytes instead
    sizing = subprocess.Popen(["git", "-C", repo, "rev-list", "--objects", "--disk-usage", "HEAD", "--not",
                               "refs/remotes/{}/{}".format(remote, branch)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    total = None  # None: still measuring, 0: unknown
    process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        while True:
            draw_push(percent, time.monotonic() - started, text)
            if total is None and sizing.poll() is not None:
                total = int(sizing.stdout.read().strip() or 0)
            # Wake up even without output, so the clock keeps running
            if not select.select([process.stdout], [], [], 0.2)[0]:
                continue
            chunk = os.read(process.stdout.fileno(), 65536)
            pending += chunk.decode("utf-8", "replace")
            *lines, pending = re.split(r"[\r\n]", pending)
            if not chunk:
                lines.append(pending)
            for line in lines:
                line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line).rstrip()
                progress = PUSH_PROGRESS_RE.match(line)
                if progress:
                    phase, done, speed, count = progress.groups()
                    if done and phase in PUSH_PHASES:
                        start, end = PUSH_PHASES[phase]
                        part = int(done)
                        if phase == "Writing objects" and part < 100 and total != 0:
                            sent = speed.split() if speed else ["0", "bytes"]
                            sent = float(sent[0]) * SIZE_UNITS.get(sent[1], 1)
                            part = min(99, int(100 * sent / total)) if total else 0
                        percent = max(percent, start + (end - start) * part // 100)
                    text = "  ".join(x for x in (phase, speed or count) if x)
                elif re.match(r"[ +*=!-]\t", line):
                    status = line.split("\t")
                elif line:
                    messages.append(line)
            if not chunk:
                break
        code = process.wait()
    except KeyboardInterrupt:
        process.terminate()
        process.wait()
        draw_push(percent, time.monotonic() - started, "interrupted", final=True)
        raise
    finally:
        sizing.kill()
        sizing.communicate()

    elapsed = time.monotonic() - started
    if not code:
        if status and status[0] == "=":
            draw_push(100, elapsed, "already up to date", final=True)
            return "up to date", ""
        draw_push(100, elapsed, "pushed  " + (status[2] if status else ""), final=True)
        return "pushed", ""

    draw_push(percent, elapsed, "FAILED", final=True)
    output = "\n".join(messages)
    if "Authentication failed" in output:
        return "login", "login refused by {}".format(login["url"] if login else remote)
    if status and status[0] == "!" and re.search(r"fetch first|non-fast-forward", status[2]):
        return "failed", "{} {} has commits this checkout doesn't; get them first: git -C {} pull --no-rebase {} {}".format(
            remote, branch, short_dir(repo), remote, branch)
    reasons = [x for x in messages if re.match(r"(remote|error|fatal):", x)
               and not x.startswith("error: failed to push some refs")]
    if status and status[0] == "!":
        reasons.append(status[2])
    return "failed", "\n    ".join(reasons[-6:] or messages[-3:] or ["git push exited with {}".format(code)])


def push_forks(args):
    """ Pushes the merged forks one at a time, asking for the login only once.
    Returns True when nothing failed """
    if args.repos_to_merge:
        paths = [path.rstrip("/") for path in args.repos_to_merge]
    else:
        paths = report_forks(args.branch_to_merge)
    if not paths:
        print("No forks to push")
        return True
    targets = repo_project_targets()
    if not targets:
        raise RuntimeError("'repo manifest' failed; run this from a synced source")

    plan, problems = [], []
    for path in paths:
        repo = os.path.join(WORKING_DIR, path)
        remote, branch = targets.get(path, (None, None))
        if not os.path.exists(os.path.join(repo, ".git")):
            problems.append((path, "no checkout"))
        elif not remote or not branch:
            problems.append((path, "remote or branch not found in the manifest"))
        elif git_out(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).strip():
            problems.append((path, "merge not finished; resolve the conflicts and commit first"))
        else:
            url = git_out(repo, "remote", "get-url", "--push", remote, check=False).strip()
            if not url:
                problems.append((path, "git remote {} not found".format(remote)))
                continue
            parts = urllib.parse.urlsplit(url)
            # Only http(s) needs a login here; ssh uses its own keys
            site = "{}://{}".format(parts.scheme, parts.netloc.rpartition("@")[2]) \
                if parts.scheme in ("http", "https") else None
            plan.append((path, repo, remote, branch, site))

    print("\n{} fork(s) to push:".format(len(plan)))
    for path, _, remote, branch, _ in plan:
        print("  {:45} -> {} {}".format(path, remote, branch))
    for path, why in problems:
        print("  {:45} NOT pushed: {}".format(path, why))
    if args.dry_run:
        print("Dry run: nothing pushed")
        return not problems

    # One login per site, asked before the first push; the forks are all on GitHub
    logins = {}
    for site in dict.fromkeys(item[4] for item in plan if item[4]):
        if not sys.stdin.isatty():
            raise RuntimeError("a terminal is needed to ask for the login of " + site)
        print("\nLogin for {} (asked only once)".format(site))
        user = input("Username: ").strip()
        password = getpass.getpass("Password or token: ")
        if not user or not password:
            print("Nothing pushed.")
            return False
        logins[site] = dict(url=site, user=user, password=password)

    started = time.monotonic()
    counts, refused = {"pushed": 0, "up to date": 0}, set()
    interrupted = False
    for index, (path, repo, remote, branch, site) in enumerate(plan, 1):
        if interrupted or site in refused:
            problems.append((path, "interrupted" if interrupted else "skipped, login refused"))
            continue
        print("\n[{}/{}] {} -> {} {}".format(index, len(plan), path, remote, branch), flush=True)
        try:
            state, detail = push_repo(repo, remote, branch, logins.get(site))
        except KeyboardInterrupt:
            interrupted = True
            problems.append((path, "interrupted"))
            continue
        if state in counts:
            counts[state] += 1
            continue
        if state == "login":
            refused.add(site)
        problems.append((path, detail))

    print("\nPushed: {}  Already up to date: {}  Not pushed: {}  Total time: {}".format(
        counts["pushed"], counts["up to date"], len(problems), clock(time.monotonic() - started)))
    for path, why in problems:
        print("  {}: {}".format(path, why))
    return not problems


def print_results(tags):
    """ Prints all all repos that will need to be manually fixed """
    if REPOS_RESULTS["Failures"]:
        print("\nThese repos failed to merge, fix manually: ")
        for failure in REPOS_RESULTS["Failures"]:
            print(failure)
    if REPOS_RESULTS["Successes"]:
        print("\nRepos that merged successfully: ")
        for success in REPOS_RESULTS["Successes"]:
            print(success)
    print()
    if not REPOS_RESULTS["Failures"] and REPOS_RESULTS["Successes"]:
        print(
            "{0} merged successfully! Compile and test before pushing to GitHub.".format(
                ", ".join(tags)
            )
        )
    elif not REPOS_RESULTS["Failures"] and not REPOS_RESULTS["Successes"]:
        print("No repo needed a merge")


def main():
    """Updates the manifest to the CLO tags, merges the AOSPA forks
    and reports all repos that need to be fixed manually"""

    parser = argparse.ArgumentParser(description="Merge a CLO revision.")
    parser.add_argument(
        "branch_to_merge",
        metavar="tag",
        nargs="?",
        type=str,
        help="a tag from git.codelinaro.org: LA.QSSI updates system.xml and also vendor.xml/wlan.xml "
             "(see --vendor-tag); LA.VENDOR updates only vendor.xml/wlan.xml. The forks are merged with it",
    )
    parser.add_argument(
        "--repos",
        dest="repos_to_merge",
        nargs="*",
        type=str,
        help="path of repos to merge",
    )
    parser.add_argument(
        "--merge-manifest",
        dest="merge_manifest",
        action="store_true",
        help="(default now) update the manifest to the CLO tag",
    )
    parser.add_argument(
        "--no-manifest",
        dest="no_manifest",
        action="store_true",
        help="do not touch the manifest, only merge the AOSPA repos",
    )
    parser.add_argument(
        "--manifest-only",
        dest="manifest_only",
        action="store_true",
        help="only update the manifest, do not merge any repo",
    )
    parser.add_argument(
        "--latest",
        action="store_true",
        help="use the newest published build of the tag's release line",
    )
    parser.add_argument(
        "--sync-projects",
        dest="sync_projects",
        action="store_true",
        help="also add/remove projects so the updated manifests match the CLO tags exactly",
    )
    parser.add_argument("--vendor-tag", dest="vendor_tag", metavar="TAG",
                        help="vendor tag used for vendor.xml/wlan.xml along with an LA.QSSI tag, or a line "
                             "to take its newest tag (default: {})".format(VENDOR_LINE))
    parser.add_argument("--no-vendor", dest="no_vendor", action="store_true",
                        help="with an LA.QSSI tag, do not touch vendor.xml/wlan.xml")
    parser.add_argument("--manifest-dir", dest="manifest_dir", default="manifest",
                        help="manifest checkout in the source root to commit/push (default: manifest)")
    parser.add_argument("--manifest-url", dest="manifest_url", help="override the CLO manifest repo URL of the given tag")
    parser.add_argument("--manifest-branch", dest="manifest_branch", help="override the manifest push branch")
    parser.add_argument("--all-forks", dest="all_forks", action="store_true",
                        help="merge every fork from aospa.xml/forks.xml, skipping the bulletin and CLO-change checks")
    parser.add_argument("--bulletin-only", dest="bulletin_only", action="store_true",
                        help="merge only forks in the security bulletin, skip other CLO updates")
    parser.add_argument("-j", "--jobs", type=int, default=min(8, os.cpu_count() or 4),
                        help="parallel jobs when checking forks against the tag")
    parser.add_argument("--bulletin-url", dest="bulletin_url", default=None,
                        help="bulletin URL template with {month} as YYYY-MM and {year} as YYYY")
    parser.add_argument("--verbose", action="store_true", help="also list the projects skipped because they are forks")
    parser.add_argument("--push-forks", dest="push_forks", action="store_true",
                        help="only push the forks merged according to merge-repos.txt (or the ones in --repos), "
                             "one at a time and asking for the login once; nothing is merged")
    parser.add_argument("--no-push", dest="no_push", action="store_true",
                        help="do not ask to push the manifest at the end")
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="Dry run the merge script (for testing purposes)",
    )
    args = parser.parse_args()
    if args.push_forks:
        try:
            sys.exit(0 if push_forks(args) else 1)
        except (RuntimeError, OSError, Et.ParseError) as error:
            sys.exit("Fork push failed: {}".format(error))
        except (KeyboardInterrupt, EOFError):
            sys.exit("\nInterrupted, nothing pushed.")
    if not args.branch_to_merge:
        parser.error("the tag to merge is required")
    tag = args.branch_to_merge
    is_system = "LA.QSSI" in tag
    is_vendor = tag.startswith("LA.VENDOR.")
    if args.no_manifest and (args.manifest_only or args.sync_projects):
        parser.error("--no-manifest cannot be combined with --manifest-only/--sync-projects")
    if not (is_system or is_vendor) and (args.manifest_only or args.sync_projects or args.latest):
        parser.error("--manifest-only/--sync-projects/--latest need an LA.QSSI or LA.VENDOR tag")
    if (args.vendor_tag or args.no_vendor) and not is_system:
        parser.error("--vendor-tag/--no-vendor go with an LA.QSSI tag")
    if args.vendor_tag and (args.no_vendor or not args.vendor_tag.startswith("LA.VENDOR.")):
        parser.error("--vendor-tag needs an LA.VENDOR tag and cannot be combined with --no-vendor")
    args.merge_manifest = (is_system or is_vendor) and not args.no_manifest
    vendor_tag = None
    try:
        if is_vendor:
            tag = vendor_tag = resolve_vendor_tag(tag, args.latest, args.manifest_url)
        elif args.merge_manifest and not args.no_vendor:
            vendor_tag = resolve_vendor_tag(args.vendor_tag or VENDOR_LINE, False)
    except RuntimeError as error:
        sys.exit("Vendor tag not found, nothing was changed: {}{}".format(
            error, "\nUse --no-vendor to update only system.xml." if is_system else ""))

    if is_system:
        try:
            latest = newest_tag(tag, args.manifest_url)
        except RuntimeError as error:
            print("Could not list CLO tags: {}".format(error))
            latest = None
        family = tag_family(tag)
        if latest and latest != tag and int(family.match(latest).group(1)) > int(family.match(tag).group(1)):
            if args.latest:
                print("Using newest tag: {} (asked {})".format(latest, tag))
                tag = latest
            else:
                print("Note: newer tag available: {} (use --latest to take it)".format(latest))
    branch = "refs/tags/{}".format(tag)
    if is_system:
        last = git_out(os.path.join(WORKING_DIR, "frameworks", "base"), "log", "-1", "--merges",
                       "--format=%s", "--grep=^Merge tag 'LA\\.QSSI", "HEAD", check=False) \
            if os.path.isdir(os.path.join(WORKING_DIR, "frameworks", "base")) else ""
        match = re.search(r"'(LA\.QSSI[^']+)'", last)
        if match and tag_family(match.group(1)) and not tag_family(match.group(1)).match(tag):
            print("WARNING: last tag merged in frameworks/base is {}; {} is a different release line. "
                  "Its history may not include the older tags.".format(match.group(1), tag))

    # 0) Security bulletin: which org forks this tag actually needs to touch
    selection = None
    if is_system and not args.manifest_only and not args.repos_to_merge:
        if args.all_forks:
            selection = org_forks()
        else:
            try:
                selection = bulletin_selection(tag, args)
            except (RuntimeError, OSError, ValueError) as error:
                print("Security bulletin check failed: {}".format(error))
                print("Nothing was changed. Fix the access or use --all-forks to merge every fork.")
                return

    # 1) system.xml, vendor.xml and wlan.xml: update the hashes of every CLO project that changed
    if args.merge_manifest:
        try:
            merge_manifest(tag if is_system else None, vendor_tag, args)
        except (RuntimeError, OSError, Et.ParseError) as error:
            print("Manifest update failed: {}".format(error))
            return
        SELECTION_REPORT["manifest"] = not args.dry_run

    # 2) AOSPA org repos (aospa.xml forks): merge the same tag
    if not args.manifest_only:
        default_repos = list_default_repos(is_system)
        if args.repos_to_merge:
            missing = [repo for repo in args.repos_to_merge if repo not in default_repos]
            if missing:
                nice_error()
                print("Not in {}: {}".format("system.xml" if is_system else "vendor.xml", ", ".join(missing)))
                return
            repo_lst = {repo: default_repos[repo] for repo in args.repos_to_merge}
        elif selection is not None:
            repo_lst = selection
        else:
            read_custom_manifest(default_repos)
            repo_lst = dict(REPOS_TO_MERGE)
        if args.dry_run:
            if "tag" in SELECTION_REPORT:
                print_selection_report(dry_run=True)
            else:
                print(sorted(repo_lst))
            return
        if repo_lst:
            force_sync(repo_lst)
            merge(repo_lst, branch)
            os.chdir(WORKING_DIR)
            print_results([tag])
            SELECTION_REPORT["merged"] = True
        else:
            print("No AOSPA repos to merge")
        # What was picked from CLO and from our forks, before asking to push
        print_selection_report()
        if "tag" in SELECTION_REPORT and repo_lst:
            print("After testing, push the forks with: merge-clo.py --push-forks")

    # 3) Only now, with the merge finished, offer to publish the manifest
    if args.merge_manifest and not args.dry_run:
        if not args.no_push:
            try:
                offer_manifest_push(args)
            except RuntimeError as error:
                print("Manifest push failed: {}".format(error))
        print("\nRun 'repo sync' to move the CLO projects to the new revisions.")

if __name__ == "__main__":
    # execute only if run as a script
    main()
