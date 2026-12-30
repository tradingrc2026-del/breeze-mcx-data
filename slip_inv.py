import re,collections,sys,glob,os
import pandas as pd
F=glob.glob("data/CRUDE/*/*.csv.gz");print("files",len(F))
g=collections.defaultdict(lambda:collections.defaultdict(list))
for f in F:
    a,d=f.split("/")[-2],os.path.basename(f)[:10];p=a.split("_");g[d][p[0]].append((p[1],p[2] if len(p)>2 else ""))
D=sorted(g);print("days",len(D),D[0],D[-1]);print(collections.Counter(x[:7] for x in D))
for d in D[::12]+D[-3:]:
    print(d,{k:(len(v),sorted({e for e,_ in v}),sorted(s for _,s in v)[:1],sorted(s for _,s in v)[-1:]) for k,v in g[d].items()})
for d in D[::20]:
    for k in ("FUT","CE"):
        fs=[f for f in F if d in f and "/"+k+"_" in f]
        if fs:
            x=pd.read_csv(fs[len(fs)//2]);print(fs[len(fs)//2],len(x),list(x.columns));print(x.iloc[[0,-1]].to_string())
