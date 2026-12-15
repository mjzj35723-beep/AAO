from __future__ import annotations
import hashlib, json, re
from collections import Counter
from pathlib import Path
ROOT=Path(__file__).resolve().parent
def load(n): return json.loads((ROOT/n).read_text(encoding="utf-8"))
def sha(n): return hashlib.sha256((ROOT/n).read_bytes()).hexdigest()
tasks_doc, details_doc, manifest = load("tasks.json"), load("details.full.json"), load("manifest.json")
tasks, details=tasks_doc["tasks"], details_doc["tasks"]
assert len(tasks)==3000 and Counter(t["block"] for t in tasks)=={"products":1000,"services":1000,"talent":1000}
assert len({t["task_id"] for t in tasks})==3000 and len({t["task_text"] for t in tasks})==3000
assert len(details)==3000 and set(details)=={t["task_id"] for t in tasks}
slots=[]; entities=[]; product_names=[]; service_names=[]; talent_profile_ids=[]; talent_bundles=[]; talent_soc_partitions={"development":set(),"validation":set(),"test":set()}
for t in tasks:
    assert len(t["candidates"])==4
    assert len({c["candidate_id"] for c in t["candidates"]})==4
    if t["block"]=="talent":
        match=re.search(r"\b\d{2}-\d{4}\.\d{2}\b",t["task_text"]); assert match
        talent_soc_partitions[t["partition"]].add(match.group(0))
    slots += [(t["task_id"],c["candidate_id"]) for c in t["candidates"]]
    assert set(details[t["task_id"]])=={c["candidate_id"] for c in t["candidates"]}
    for cid, row in details[t["task_id"]].items():
        action=row.get("action_options",{})
        entities += action.get("option_ids",[]) or action.get("candidate_ids",[])
        presentation=row.get("presentation",{})
        if t["block"]=="products":
            product_names += [item["display_name"] for item in presentation.get("offer_options",[])]
        elif t["block"]=="services":
            service_names += [item["display_name"] for item in presentation["offer"]["service_details"]["options"]]
        else:
            for profile in presentation["offer"]["candidates"]:
                assert set(profile) <= {"candidate_id","consent_state","profile_text","skills","required_skill_mapping"}
                profile_text=profile.get("profile_text","")
                if profile_text:
                    narrative=re.fullmatch(r"Synthetic work-sample record documents these O\*NET skill areas: ([^\n]+)\.",profile_text)
                    assert narrative, f"non-template talent narrative: {t['task_id']}/{profile['candidate_id']}"
                    narrative_skills={x.casefold().strip() for x in narrative.group(1).split(";")}
                    profile_skills={x.casefold().strip() for x in profile.get("skills",[])}
                    if profile_skills: assert narrative_skills==profile_skills
                talent_profile_ids.append(profile["candidate_id"])
                skill_list=profile.get("skills",[])
                if not skill_list:
                    skill_list=profile["profile_text"].split("documents these O*NET skill areas: ",1)[1].rstrip(" .").split(";")
                talent_bundles.append(tuple(sorted(x.casefold().strip() for x in skill_list)))
assert all(Counter(t["partition"] for t in tasks if t["block"]==b)=={"development":250,"validation":250,"test":500} for b in ("products","services","talent"))
assert all(talent_soc_partitions[a].isdisjoint(talent_soc_partitions[b]) for a,b in (("development","validation"),("development","test"),("validation","test")))
assert len(slots)==len(set(slots))==12000
assert len(entities)==len(set(entities))==15000
assert len(product_names)==len(set(product_names))==5000
assert len(service_names)==len(set(service_names))==5000
assert len(talent_profile_ids)==len(set(talent_profile_ids))==5000
assert len(talent_bundles)==len(set(talent_bundles))==5000
assert sha("tasks.json")==manifest["tasks_sha256"] and sha("details.full.json")==manifest["details_full_sha256"]
for k in ("correct_candidate_id","correct_entity_id","private_provenance","label_quality","focal_candidate_id"):
    blob=json.dumps(tasks_doc,ensure_ascii=False)+json.dumps(details_doc,ensure_ascii=False)
    assert k not in blob
print(json.dumps({"status":"PASS","tasks":3000,"task_candidate_slots":12000,"selectable_entities":15000,"unique_entity_ids":15000,"unique_product_names":len(set(product_names)),"unique_service_names":len(set(service_names)),"unique_talent_profiles":len(set(talent_profile_ids)),"unique_talent_skill_bundles":len(set(talent_bundles)),"talent_soc_split_overlap":0,"private_labels_present":(ROOT/"labels.private.json").exists()},ensure_ascii=False))

