"""Agrega linhas FLASH_METRIC de logs de texto por região e DC."""
import csv
import fileinput
import json
import math
import statistics
import sys
from collections import defaultdict

fields = ['build','region','dc','group','mode','source']
times = ['initial_ms','opening_read_ms','db_ms','reaction_ms','rpc_ms','observed_ms']
groups = defaultdict(list)
for line in fileinput.input(encoding='utf8'):
    if "FLASH_METRIC " not in line:
        continue
    try:
        data = json.JSONDecoder().raw_decode(line.split("FLASH_METRIC ",1)[1].lstrip())[0]
        key = tuple(str(data[k]) for k in fields)
        groups[key].append(data)
    except (KeyError,TypeError,ValueError):
        continue
out = csv.writer(sys.stdout, delimiter=';')
out.writerow(fields+['metric','n','p50_ms','p95_ms'])
for key, rows in sorted(groups.items()):
    for col in times:
        values=sorted(r[col] for r in rows if isinstance(r.get(col),(float,int)) and math.isfinite(r[col]))
        if values:
            out.writerow(list(key)+[col,len(values),round(statistics.median(values),3),
                                    round(values[math.ceil(.95*len(values))-1],3)])
