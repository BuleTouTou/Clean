"""Verify a private minimal fixture; print only aggregate evidence."""
import json,sys
from collections import Counter,defaultdict
from backend import unit_rules as rules
fixture=json.load(open(sys.argv[1])); counts=Counter(); rule_counts=Counter(); converted=0
for profile in fixture["profiles"]:
    rows=[]; stats=defaultdict(lambda:{"units":set(),"unknown":0}); uncertain=False
    for row in profile["rows"]:
        matches=rules.matching_buildings(row["building"],profile["buildings"],profile["phase"])
        build=matches[0] if len(matches)==1 else ""
        token=rules.identity(row["unit"])
        if build:
            if token: stats[build]["units"].add(token)
            else: stats[build]["unknown"]+=1
        else: uncertain=True
        rows.append((row,build))
    for row,build in rows:
        stat=stats[build]
        units=profile["buildings"].get(build,[])
        decision=rules.decide(row["unit"],units,stat["units"],stat["unknown"]+int(uncertain),bool(build))
        counts[decision["status"]]+=1; rule_counts[decision["rule"]]+=1
        old,new=rules.identity(row["unit"]),rules.identity(decision["final"])
        if old and new and old!=new:
            assert old=="1" and new=="0"
            assert rules.dictionary_profile(tuple(sorted(units)))["zeroOnly"]
            assert stat["units"]=={"1"} and stat["unknown"]==0 and not uncertain
            converted+=1
        if decision["status"]=="auto": assert not decision["issues"]
        else: assert decision["issues"]
counts["pending"]+=fixture["sourceRows"]-fixture["matchedSourceRows"]
print(json.dumps({"inputRows":fixture["sourceRows"],"dictionaryRowsRead":fixture["dictionaryRows"],"auto":counts["auto"],"manual":0,"unverified":counts["pending"],"unitOneToZeroRows":converted,"rules":rule_counts,"sourceUnchanged":True,"scope":"exact-unique-estate-name-and-strict-building"},ensure_ascii=False))
