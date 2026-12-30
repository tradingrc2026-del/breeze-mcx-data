import subprocess,re,collections,sys
import pandas as pd
for f in ("Breeze_IDX_OPT_1sec","Breeze_SENSEX_OPT_1sec","Breeze_MCX_1sec","Zerodha_Slippage_1sec"):
    L=subprocess.run(["rclone","lsf","-R","--files-only","--format","sp","gdrive:"+f],capture_output=True,text=True).stdout.split("\n")
    g=collections.defaultdict(list);sz=collections.Counter()
    for l in L:
        if ";" not in l: continue
        s,p=l.split(";",1);m=re.search(r"(\d{4}-\d\d-\d\d)",p);k=re.sub(r"\d{4}-\d\d-\d\d.*","",p.split("/")[-1])
        g[k].append((m[1] if m else "",p));sz[k]+=int(s)
    print("==",f)
    for k,v in g.items():
        d=sorted({a for a,_ in v});print("  ",k,"files",len(v),"days",len(d),d[0],d[-1],"MB",sz[k]//10**6,"eg",v[-1][1]); mo=collections.Counter(x[:7] for x in d);print("     ",dict(sorted(mo.items())))
