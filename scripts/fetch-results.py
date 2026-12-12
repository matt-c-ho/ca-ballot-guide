#!/usr/bin/env python3
"""Update data/<election>/results.json from official sources.

  python3 scripts/fetch-results.py                 # statewide props from the Secretary of State feed
  python3 scripts/fetch-results.py --local O=41250,19870 --source "Santa Clara County Registrar of Voters" \
      --source-url https://... --as-of "Nov 4, 5:00 p.m."   # enter a local measure by hand
      (add --final when the figures are the county's certified results: passed/failed, final)

State results: https://api.sos.ca.gov/returns/ballot-measures. Before Election Day that feed
serves test data, so this refuses any report stamped before polls close. It also refuses a
report that is incomplete, inconsistent, older than the one published, or where a measure
lost votes, and leaves the file unchanged. Exit code 0 = updated, 3 = nothing new, 1 = refused.

  python3 scripts/fetch-results.py --certified      # once the Secretary of State has certified

Outcomes are "leading" or "trailing" until certification. --certified first checks that the
Secretary of State has posted the Statement of Vote for this election (a page linked from its
prior-elections index; the certificate PDF on its CDN is accepted when that page can't be
reached). Only then does it write the feed's figures as "passed"/"failed", final, and mark the
file certified. Once certified, plain runs leave the statewide results alone. Exit 2 = not
certified yet. Local entries are kept as they are when the state results are refreshed.
"""
import argparse, datetime as dt, json, re, subprocess, sys
from zoneinfo import ZoneInfo


def certified_on():
    """Today's Pacific date, e.g. 'December 11, 2026' (the site shows it as 'certified <date>')."""
    d = dt.datetime.now(ZoneInfo("America/Los_Angeles"))
    return f"{d:%B} {d.day}, {d.year}"

FEED = "https://api.sos.ca.gov/returns/ballot-measures"
OFFICIAL = "https://electionresults.sos.ca.gov/returns/ballot-measures"
DIR = "data/2026-11-03"
SOV_INDEX = "https://www.sos.ca.gov/elections/prior-elections/statewide-election-results"


def load(name):
    return json.load(open(f"{DIR}/{name}", encoding="utf8"))


def polls_close(election):
    h, m = (election.get("pollsClose") or "20:00").split(":")
    return dt.datetime.fromisoformat(election["date"]).replace(hour=int(h), minute=int(m))


def parse_time(s):
    """'November 3, 2026, 8:33 p.m.' (Pacific time) -> naive datetime."""
    m = re.match(r"([A-Za-z]+ \d+, \d{4}),\s*(\d+):(\d+)\s*([ap])\.?m\.?", s.strip(), re.I)
    if not m:
        raise ValueError(f"unrecognised report time {s!r}")
    d = dt.datetime.strptime(m[1], "%B %d, %Y")
    hour = int(m[2]) % 12 + (12 if m[4].lower() == "p" else 0)
    return d.replace(hour=hour, minute=int(m[3]))


def outcome(yes, no, need, final=False):
    total = yes + no
    if not total:
        return None
    share = 100 * yes / total
    wins = yes > no if need <= 50 else share >= need
    return ("passed" if wins else "failed") if final else ("leading" if wins else "trailing")


def entry(yes, no, need, final=False):
    total = yes + no
    return {"yes": yes, "no": no, "yesPct": round(100 * yes / total, 1), "noPct": round(100 * no / total, 1),
            "outcome": outcome(yes, no, need, final), "final": final}


def curl(url):
    r = subprocess.run(["curl", "-sS", "-L", "--fail", "--max-time", "60", "-A", "Mozilla/5.0", url], capture_output=True)
    return r.returncode, r.stdout.decode("utf8", "replace"), r.stderr.decode("utf8", "replace")[:200].strip()


def statement_of_vote(election):
    """URL of the Secretary of State's Statement of Vote for this general election, or None if not posted."""
    d = dt.date.fromisoformat(election["date"])
    slug = f"general-election-{d.strftime('%B').lower()}-{d.day}-{d.year}"
    page = f"{SOV_INDEX}/{slug}/statement-vote"
    code, index, err = curl(SOV_INDEX)
    if code == 0:
        if f"{slug}/statement-vote" not in index:
            return None
        code, body, err = curl(page)
        if code == 0 and "Statement of Vote" in body and d.strftime("%B ") + f"{d.day}, {d.year}" in body:
            return page
        return None
    print(f"NOTE: could not reach {SOV_INDEX} ({err}); checking the certificate PDF instead")
    pdf = f"https://elections.cdn.sos.ca.gov/sov/{d.year}-general/sov/18-sov-certificate.pdf"
    code, body, err = curl(pdf)
    if code == 0 and body.startswith("%PDF"):
        return page
    if code and "404" not in err:
        refuse(f"could not reach {SOV_INDEX} or {pdf} ({err}); add www.sos.ca.gov and elections.cdn.sos.ca.gov to the network allowlist")
    return None


def refuse(msg):
    print(f"REFUSED: {msg}. results.json left unchanged.")
    sys.exit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="append", default=[], metavar="ID=YES,NO", help="enter a local measure by hand")
    ap.add_argument("--source", help="who published the --local figures")
    ap.add_argument("--source-url", help="where the --local figures were published")
    ap.add_argument("--as-of", help="when the --local figures were published, as shown on the source")
    ap.add_argument("--certified", action="store_true", help="write the certified statewide results")
    ap.add_argument("--final", action="store_true", help="the --local figures are the county's certified results")
    a = ap.parse_args()

    election = load("election.json")
    measures = {}
    for j in election["jurisdictions"]:
        for m in load(j["file"]):
            measures[m["id"]] = (j["id"], m.get("passPct") or 50)
    state_ids = {k for k, (j, _) in measures.items() if j == "ca"}
    results = load("results.json")
    old = dict(results.get("measures") or {})

    if a.final and not a.local:
        refuse("--final is for --local figures; use --certified for the statewide results")
    if a.local:
        if not (a.source and a.source_url and a.as_of):
            refuse("--local needs --source, --source-url and --as-of so the page can say where the figures came from")
        for item in a.local:
            m = re.fullmatch(r"([A-Za-z0-9]+)=(\d+),(\d+)", item.replace(" ", ""))
            if not m or m[1] not in measures or m[1] in state_ids:
                refuse(f"{item!r} is not ID=YES,NO for a local measure ({', '.join(sorted(set(measures) - state_ids))})")
            was = old.get(m[1]) or {}
            if was.get("final") and not a.final:
                refuse(f"{m[1]} is already certified; pass --final to correct its certified figures")
            e = entry(int(m[2]), int(m[3]), measures[m[1]][1], final=a.final)
            e.update(source=a.source, sourceUrl=a.source_url, updated=a.as_of)
            results["measures"][m[1]] = e
            print(f"{m[1]}: {e['yesPct']}% yes ({e['yes']:,} / {e['no']:,}), {e['outcome']}")
    else:
        if results.get("status") == "final":
            print("No change: the statewide results are already certified.")
            sys.exit(3)
        sov = None
        if a.certified:
            sov = statement_of_vote(election)
            if not sov:
                print("NOT CERTIFIED YET: the Secretary of State has not posted the Statement of Vote. results.json left unchanged.")
                sys.exit(2)
        raw = subprocess.run(["curl", "-sS", "--fail", "--max-time", "60", "-A", "Mozilla/5.0", FEED], capture_output=True)
        if raw.returncode:
            refuse(f"could not fetch {FEED}: {raw.stderr.decode()[:200]}")
        feed = json.loads(raw.stdout)
        when = parse_time(feed.get("ReportingTime", ""))
        if when < polls_close(election):
            refuse(f"report time {feed['ReportingTime']} is before polls close, so it may be test data")
        if old and results.get("reportTime") and when < dt.datetime.fromisoformat(results["reportTime"]):
            refuse(f"report time {feed['ReportingTime']} is older than the published {results['reportTime']}")
        if results.get("reportTime") == when.isoformat() and not a.certified:
            print(f"No change: still the report of {feed['ReportingTime']}.")
            sys.exit(3)
        rows = {str(int(r["Number"])): r for r in feed.get("ballot-measures", [])}
        if set(rows) != state_ids:
            refuse(f"feed lists propositions {sorted(rows, key=int)}, expected {sorted(state_ids, key=int)}")
        new = {}
        for pid, r in rows.items():
            yes, no = int(r["yesVotes"]), int(r["noVotes"])
            e = entry(yes, no, measures[pid][1], final=a.certified)
            if abs(e["yesPct"] - float(r["yesPercent"])) > 0.15:
                refuse(f"Prop {pid}: feed says {r['yesPercent']}% yes but its counts give {e['yesPct']}%")
            was = old.get(pid)
            if was and was.get("yes") is not None and yes + no < (was["yes"] + was["no"]) * 0.99:
                refuse(f"Prop {pid}: total votes fell from {was['yes'] + was['no']:,} to {yes + no:,}")
            new[pid] = e
        for pid, e in new.items():
            was = old.get(pid)
            flip = f" (was {was['outcome']})" if was and was.get("outcome") != e["outcome"] else ""
            print(f"Prop {pid}: {e['yesPct']}% yes, {e['outcome']}{flip}")
            results["measures"][pid] = e
        if a.certified:
            results.update(status="final", reportTime=when.isoformat(),
                           updated=certified_on(),
                           source="California Secretary of State, certified results", sourceUrl=sov)
        else:
            results.update(status="partial", reportTime=when.isoformat(),
                           updated=f"{feed['ReportingTime']} PT · {feed.get('Reporting', '').strip()}",
                           source="California Secretary of State, semi-official results", sourceUrl=OFFICIAL)

    with open(f"{DIR}/results.json", "w", encoding="utf8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print("Updated results.json")


if __name__ == "__main__":
    main()
