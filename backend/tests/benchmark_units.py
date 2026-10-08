"""Offline, synthetic whole-batch unit analysis benchmark. Run as a module."""
import json, resource, sys, time
from backend import core, unit_service

def run(size):
    estate=core.prepare_estate({"楼盘":"匿名性能样本","期名":"一期","行政区":"样例区","商圈":"样例商圈","stable_id":"benchmark"})
    buildings={f"{n}号楼":{"无单元"} for n in range(1,251)}
    task={"id":"benchmark", "kind":"sale", "managed_dictionary":True,"unit_rules_version":"1.0",
        "mapping":{"小区":"小区","栋幢":"栋幢","单元":"单元"},"building_reviews":[],"estate_reviews":[],
        "estate_auto":{core.community_decision_key("匿名性能样本",b):{"estate":estate,"method":"样例确认","confidence":1} for b in buildings},
        "_dictionary_snapshot":{"version":1,"unit_catalog":{"by_identity":{"benchmark":buildings}},"estates":[estate]},
        "rows":[{"_row":i+2,"小区":"匿名性能样本","栋幢":f"{i%250+1}号楼","单元":"1" if i%250<200 else str(i%3)} for i in range(size)]}
    before=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    started=time.perf_counter(); unit_service.analyze(task); seconds=time.perf_counter()-started
    started=time.perf_counter(); page=unit_service.page(task,state="all"); page_seconds=time.perf_counter()-started
    result={"rows":size,"analysisSeconds":round(seconds,4),"pageSeconds":round(page_seconds,4),
        "pageBytes":len(json.dumps(page,ensure_ascii=False).encode()),"peakMiB":round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024/1024,2),
        "additionalPeakMiB":round((resource.getrusage(resource.RUSAGE_SELF).ru_maxrss-before)/1024/1024,2),"summary":unit_service.summary(task)}
    print(json.dumps(result,ensure_ascii=False))

if __name__=="__main__": run(int(sys.argv[1]) if len(sys.argv)>1 else 10000)
