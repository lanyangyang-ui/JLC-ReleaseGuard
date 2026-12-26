"""TraceKey reference pack audit. Python 3.10+, standard library. No EDA process is launched."""
import argparse, csv, hashlib, io, itertools, json, os, sys, zipfile
from pathlib import Path
sys.dont_write_bytecode = True
from audit import AuditConfig, audit_epcb2
from verify_family import verify_family
from mfg_audit import audit_pack, diff_packs, _strip_private

S = Path('01-嘉立创EDA工程')
E = Path('02-原生预览与制造资料')
R = Path('03-验证报告')
TAGS = ['A-S', 'A-L', 'B-S', 'B-L']
FIELDS = ('Unique ID', 'Channel ID', 'Value', 'Device', 'Symbol', 'Footprint', 'FootprintName',
          'DeviceName', 'Manufacturer', 'Manufacturer Part', 'LCSC Candidate', 'Convert to PCB', 'Add into BOM')

def require(ok, message):
    if not ok:
        raise ValueError(str(message))

def read(path):
    return json.loads(path.read_bytes())

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def to_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')

def get_net(path):
    parts, pins = {}, {}
    for uid, comp in read(path)['components'].items():
        props = comp['props']
        name = props['Designator']
        require(name not in parts and props['Unique ID'] == uid, (path, name))
        parts[name] = {key: props[key] for key in FIELDS}
        for num, pin in comp['pinInfoMap'].items():
            require(num == pin['number'] and pin['net'], (name, num))
            pins[name+'.'+num] = pin['net']
    return parts, pins

def intended(variant):
    a = variant.startswith('A')
    refs = {'J1':'GND 3V3 ID2 ID1 ID0 SKU 3V3 GND', 'R1':'ID2 '+('3V3' if a else 'GND'),
            'R2':'ID1 '+('GND' if a else '3V3'), 'R3':'ID0 3V3', 'R4':'3V3 SKU', 'R5':'SKU GND',
            'R6':'3V3 LED_A', 'C1':'3V3 GND', 'C2':'SKU GND', 'D1':'GND LED_A'}
    return {f'{ref}.{i}': name for ref, names in refs.items() for i, name in enumerate(names.split(), 1)}

def verify_one(tag, write):
    name = 'TraceKey-'+tag
    src, out, rep = S/name, E/tag, R/tag
    log = read(rep/'audit.json')
    require(log['source_unchanged'] and tag == log['variant'], tag)
    require(len(log['files']) == 4 and len(log['exports']) == 9, 'incomplete manifest')
    for folder, files in ((src, log['files']), (out, log['exports'])):
        for rel, digest in files.items():
            require(sha(folder/rel) == digest, 'Changed since native verification: '+str(folder/rel))
    profile = read(src/(name+'.eprj3'))['profile']
    tree = read(rep/'tree.json')
    require(tree['ready'] and len(tree['boards']) == 1, 'board count')
    board = tree['boards'][0]
    sch, pcb = read(rep/'sch.json'), read(rep/'pcb.json')
    require(board['name'] == name and board['uuid'] in profile['boards'], 'board name/UUID')
    require(board['uuid'] == sch['board']['uuid'] == pcb['board']['uuid'], 'board association')
    require(board['schematic']['uuid'] == sch['sheet']['uuid'] in profile['schematics'], 'SCH association')
    require(board['pcb']['uuid'] == pcb['pcb']['uuid'] in profile['pcbs'], 'PCB association')
    require(sch['page']['uuid'] in profile['sheets'] and pcb['components'] == 10 and pcb['copper'] == 51, 'readback')
    for key in ['schDRC', 'pcbDRC']:
        require(read(rep/(key+'.json')) == {'pass':True,'issues':[]}, tag+' '+key)
    for key in ('PCB1.epcb2','P1.esch2','Schematic1.ecfg'):
        fmt = read(rep/(key+'.format.json'))
        require(fmt['ok'] and not (fmt['summary']['error'] or fmt['summary']['warning']), 'Format: '+key)
    geom = audit_epcb2(src/'pcb/PCB1.epcb2', AuditConfig(min_clearance_mil=.15/.0254,
             min_edge_clearance_mil=.30/.0254, strict_warnings=True))
    require(geom['verdict']=='PASS', geom['finding_counts'])
    g = geom['summary']; counts = g['counts']; conn = g['connectivity']
    require([counts[k] for k in ('components','pth_pads','smd_pads','vias','copper_lines_layer1','copper_lines_layer2')]
            == [10,8,18,1,40,11], counts)
    require(not g['arcs']['copper_arc_count'] and g['trace_angles']['max_angle_deviation_deg']==0, tag+' routing')
    require(conn['multi_pad_nets_connected']==7 and not any(conn[k] for k in ('open_nets','short_components','floating_copper_components')), 'copper graph')
    pack = audit_pack(out/'Gerber.zip',out/'PCB.ipc',out/'BOM.tsv',out/'CPL.tsv',
                      src/'sch/Schematic1/P1.esch2',tag)
    require(pack['pass'] and not pack['warnings'], (pack['issues'],pack['warnings']))
    gt = pack['gerber']['summary']
    require([gt[k] for k in ('copper_layer_count','total_copper_track_segments','total_copper_track_arcs',
           'total_copper_non_45_segments','total_pth_component_holes','total_via_holes','total_unique_plated_holes')]
           == [2,51,0,0,8,1,9], gt)
    j = pack['gerber']['j1_drill_check']
    require(j['pass'] and j['drill_diameters_mm']==[1.0668] and j['pitches_mm']==[2.54]*7, j)
    sch_parts, sch_net = get_net(out/'SCH.net')
    pcb_parts, pcb_net = get_net(out/'PCB.net')
    require(sch_parts == pcb_parts and len(sch_parts)==10, 'component metadata diff')
    with zipfile.ZipFile(out/'Gerber.zip') as z:
        require(z.testzip() is None, 'Gerber ZIP integrity')
        fp = json.loads(z.read('FlyingProbeTesting.json'))
        paste = z.read('Gerber_TopPasteMaskLayer.GTP').count(b'D03*')
    require(paste==18 and fp['lengthUnit']=='mil', 'paste count / placement units')
    probe = {}
    for row in fp['pins']['rows']:
        key = row[1].replace('_','.')
        require(probe.setdefault(key, row[6]) == row[6], 'conflicting duplicate: '+key)
    sources = {'spec':intended(tag), 'esch2':pack['sch']['pin_nets'], 'SCH.net':sch_net,
               'PCB.net':pcb_net, 'IPC-D-356A':pack['ipc']['pin_nets'], 'FlyingProbe':probe}
    for key, pins in sources.items():
        require(pins==sources['spec'] and len(pins)==26 and len(set(pins.values()))==7,
                (tag,key,sorted(set(pins.items()) ^ set(sources['spec'].items()))))
    bom, cpl = pack['bom']['parts'], pack['cpl']['placements']
    require(len(fp['components']['rows'])==10 and set(row[1] for row in fp['components']['rows'])==set(cpl)==set(bom)==set(sch_parts), 'component sets')
    for _,ref,layer,x,y,rot in fp['components']['rows']:
        p, b, c = sch_parts[ref], bom[ref], cpl[ref]
        require((p['Value'],p['FootprintName'],p['Manufacturer Part'])==(b['value'],b['footprint'],b['mpn']), ref+' BOM')
        require((c['value'],c['footprint'])==(b['value'],b['footprint']), ref+' CPL')
        require(c['layer']==layer and rot==c['rotation'] and abs(x*.0254-c['mid_x_mm'])<.001
                and abs(y*.0254-c['mid_y_mm'])<.001, ref+' placements')
    require(bom['R5']['ohms']==(3300 if tag.endswith('S') else 15000), 'SKU resistor')
    report = dict(variant=tag, native_drc_from_record={'sch':True,'pcb':True},board=board['name'],
           native_comparison='INCONCLUSIVE: UUID call returned empty PCB networks; file call failed. See netDiff.json and fileDiff-failed.json.',
           independent_pin_check='PASS', sources=list(sources), pin_count=26, net_count=7, component_count=10,
           compared_fields=FIELDS, matched_placements=10, paste_openings=paste, pth=8, vias=1,
           traces=counts['copper_lines'], arcs=g['arcs']['copper_arc_count'], off_angle=g['trace_angles']['off_angle'],
           min_clearance_mm=g['clearance']['global_min_different_net_mm'], min_edge_mm=g['board_outline']['min_copper_edge_clearance_mm'],
           board_code=pack['tracekey']['id_code_binary'], r5_ohms=bom['R5']['ohms'])
    if write:
        to_json(rep/'几何.json',geom);to_json(rep/'制造.json',_strip_private(pack));to_json(rep/'一致性.json',report)
        with (rep/'逐脚核对.csv').open('w',newline='',encoding='utf-8-sig') as f:
            writer=csv.writer(f);writer.writerow(['引脚',*sources,'一致性'])
            for pin in sorted(sch_net):writer.writerow([pin,*(m[pin] for m in sources.values()),'PASS'])
    print(f"{tag} PASS | 26 pins / 7 nets | 51 lines / 0 arcs | clearance {report['min_clearance_mm']} mm | {report['board_code']}, R5 {report['r5_ohms']} ohm")
    return pack,report

def main():
    ap=argparse.ArgumentParser(description='Cross-check TraceKey reference exports; no native EDA session required.')
    ap.add_argument('--write',action='store_true',help='Regenerate the independent reports in 03')
    args=ap.parse_args()
    os.chdir(Path(__file__).resolve().parents[1])
    family=verify_family(S)
    require(family['ok'] and not family['warnings'] and set(family['variants'])==set(TAGS), family['errors'])
    for tag,v in family['variants'].items():
        require(v['sch']['netlist_checked'] and v['sch']['pin_count']==26 and not v['warnings'],tag+' family check')
    packs, reports, contrasts = {},{},[]
    for tag in TAGS:packs[tag],reports[tag]=verify_one(tag,args.write)
    for a,b in itertools.combinations(TAGS,2):
        diff=diff_packs(packs[a],packs[b]); copper=a[0]!=b[0]; sku=a[2]!=b[2]
        require(diff['copper_changed']==copper and diff['assembly_changed']==sku and not diff['drill_changed'], (a,b))
        require({k['pin'] for k in diff['ipc_net_diffs']}==({'R1.2','R2.2'} if copper else set()), 'IPC revision delta')
        require({k['designator'] for k in diff['bom_diffs']}==({'R5'} if sku else set()) and not diff['cpl_diffs'], 'BOM/XY delta')
        ga,gb = [packs[t]['gerber']['layers'] for t in (a,b)]
        changed={k for k in ga if ga[k]['geom_signature']!=gb[k]['geom_signature']}
        require(set(ga)==set(gb) and changed==({'Gerber_TopLayer.GTL','Gerber_TopSilkscreenLayer.GTO'} if copper else set()),changed)
        diff['changed_geometry_layers']=sorted(changed);contrasts.append(diff)
        print(a,b,diff['classification'])
    if args.write:
        to_json(R/'工程家族.json',family);to_json(R/'四版对照.json',dict(results=reports,comparisons=contrasts))
    print('4 variants, 6 pair checks passed. DRC records are read back, not rerun.')

if __name__ == '__main__':
    try: main()
    except Exception as exc:
        print('FAIL:',repr(exc),file=sys.stderr);sys.exit(1)
