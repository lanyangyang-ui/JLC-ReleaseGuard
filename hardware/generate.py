"""Rebuild the four editable TraceKey designs from geometry, not the submitted projects.

Only the blank EDA layer/rule preferences are read. Never edit the reference trees.
"""
from collections import Counter
from hashlib import sha256
from pathlib import Path
import json

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / 'build' / 'TraceKey'
DEFAULTS = json.loads((HERE/'blank-board-defaults.json').read_text(encoding='utf-8'))

def put(f,o):
    f.write_bytes((json.dumps(o,ensure_ascii=False,indent=2)+'\n').replace('\n','\r\n').encode('utf-8'))

def blank(name):
 return dict(name=name,format='folder',profile={k:{} for k in ('boards','schematics','sheets','pcbs','panels','blockSymbols','owner','simSchematics','simulations')},config={})

def compact(d):return json.dumps(d,ensure_ascii=False,separators=(',',':'))
def uid(s,n=16):return sha256(('tk2026/2026-12-26/1.0/'+s).encode('utf-8')).hexdigest()[:n]
class Doc:
 def __init__(self,kind,uuid):self.kind=kind;self.uuid=uuid;self.rows=[]
 def new(self,typ,kv,idx=None):
  n=len(self.rows)+1;idx=idx if idx!=None else uid(self.uuid+':'+str(n));self.rows.append((typ,idx,kv));return idx
 def text(self):
  t=1798243200000;v=compact({'type':'DOCHEAD','ticket':len(self.rows)+1})+'||'+compact(dict(docType=self.kind,client=uid('client'),uuid=self.uuid,updateTime=t,version=str(t),editVersion='4.1.128',user={}))+'|\n'
  return v+''.join(compact(dict(type=ty,ticket=i,id=k))+'||'+compact(o)+'|\n' for i,(ty,k,o) in enumerate(self.rows,1))
 def canvas(self):self.new('CANVAS',dict(originX=0,originY=0,yAxisDirection='up'),'CANVAS')
 def meta(self,**kwargs):self.new('META',kwargs,'META')
class Pack:
 def __init__(self,parent,name):
  self.n=name; d=parent/name;d.mkdir(exist_ok=True,parents=True);self.p=d/(name+'.eprj3');self.pcb=d/'pcb/PCB1.epcb2';self.sch=d/'sch/Schematic1/P1.esch2';self.cfg=d/'sch/Schematic1/Schematic1.ecfg'; self.pcb.parent.mkdir(exist_ok=True);self.sch.parent.mkdir(exist_ok=True,parents=True)
  b,s,g,p=[uid(name+'-'+x) for x in 'bsgp'];self.B,self.S,self.G,self.P=b,s,g,p
  j=blank(name);pf=j['profile'];pf['boards'][b]=dict(uuid=b,title=name,zIndex=1)
  t=1798243200000;common=dict(source='',version=str(t),updateTime=t);pf['schematics'][s]=dict(uuid=s,name='Schematic1',board=b,**common);pf['sheets'][g]=dict(uuid=g,title='P1',schematic_uuid=s,zIndex=1,**common);pf['pcbs'][p]=dict(uuid=p,title='PCB1',board=b,parent_uuid='',**common);j['config']=dict(defaultSheet=g);j['default_sheet']=g;put(self.p,j)
  self.conf=Doc('SCH',s);self.conf.meta(title='Schematic1',source='',board=b,zIndex=None);self.cfg.write_text(self.conf.text(),encoding='utf-8')
  self.sheet=Doc('SCH_PAGE',g);self.sheet.meta(title='P1',schematic=s,zIndex=1);self.sheet.canvas()
  self.board=Doc('PCB',p);self.board.meta(title='PCB1',parent='',source='',board=b,zIndex=None)
 def commit(self,lib=''):
  self.sch.write_text(lib+self.sheet.text(),encoding='utf8');self.pcb.write_text(lib+self.board.text(),encoding='utf8')

assert not set(t for t,k,a in DEFAULTS)-set('CANVAS PRIMITIVE LAYER LAYER_PHYS ACTIVE_LAYER RULE_TEMPLATE RULE SILK_OPTS D3_ATTRIBUTE PREFERENCE PANELIZE'.split())
FNAME=dict(R='TK-R0805',C='TK-C0805',D='TK-LED0805-K1',J='TK-HDR-1X8-254')
SNAME=dict(R='TK-RES',C='TK-CAP',D='TK-LED',J='TK-HEADER')
JNET=('GND','3V3','ID2','ID1','ID0','SKU','3V3','GND')
PITCH=40

def symbol_id(t):return uid('SYMBOL:'+t,32)
def footprint_id(t):return uid('FOOTPRINT:'+t,32)
def device_id(t,v):return uid('DEVICE:'+t+v,32)
def part(t):return SNAME[t]+'.1'
def padid(t,n):return uid('pad:'+t+str(n))
def schitem(d):return dict(locked=False,groupId='',zIndex=len(d.rows)+1,yAxisDirection='up',**({'partId':d.pid} if hasattr(d,'pid') else {}))
def font(x,y,size=12,color=None,align='LEFT_MIDDLE',bold=False):
 return dict(x=x,y=y,rotation=0,color=color,fillColor=None,fontFamily=None,fontSize=size,strikeout=False,underline=False,italic=False,fontWeight=bold,align=align,version='2.0')
def sa(d,parent,k,v,x=None,y=None,size=12,align='LEFT_MIDDLE',visible=False,color=None):
 return d.new('ATTR',dict(**schitem(d),**font(x,y,size,color,align),parentId=parent,key=k,value=v,keyVisible=False,valueVisible=visible))
def st(d,x,y,txt,size=14,color=None,align='LEFT_MIDDLE',bold=False):
 return d.new('TEXT',dict(**schitem(d),**font(x,y,size,color,align,bold),value=txt))
def pen(color=None,w=None):return dict(strokeColor=color,strokeStyle=None,fillColor=None,strokeWidth=w,fillStyle=None)
def poly(d,pts,color=None,w=None,closed=False):
 return d.new('POLY',dict(**schitem(d),points=[dict(x=x,y=y) for x,y in pts],closed=closed,**pen(color,w)))
def rect(d,a,b,c,e,color=None,w=None):
 return d.new('RECT',dict(**schitem(d),dotX1=a,dotY1=b,dotX2=c,dotY2=e,radiusX=0,radiusY=0,rotation=0,**pen(color,w)))
def symbol(t):
 d=Doc('SYMBOL',symbol_id(t));d.meta(title=SNAME[t],source='',tags=['TraceKey'],description='TraceKey / '+SNAME[t],docType=2);d.canvas();d.pid=part(t)
 d.new('PART',dict(BBOX=([-28,-158,15,158] if t=='J' else [-10,-10,14,17]),title=d.pid),d.pid)
 sa(d,d.pid,'Symbol',SNAME[t]);sa(d,d.pid,'Designator',t+'?')
 if t=='J':
  rect(d,-28,-158,15,158);pins=[(35,140-PITCH*i,180,20,str(i+1)) for i in range(8)]
  for i,y in enumerate(range(140,-141,-40)):
   rect(d,-19,y-3,-13,y+3);poly(d,[(-13,y),(-8,y)]);st(d,3,y,str(i+1),12,None,'CENTER_MIDDLE')
 else:
  length={'R':10,'C':17,'D':13}[t];pins=[(-20,0,0,length,'K' if t=='D' else '1'),(20,0,180,length,'A' if t=='D' else '2')]
  if t=='R':rect(d,-10,-4,10,4)
  if t=='C':
   for x in (-3,3):poly(d,[(x,-9),(x,9)],w=2)
  if t=='D':
   poly(d,[(-7,-8),(-7,8)],w=2);poly(d,[(7,-8),(-7,0),(7,8)],closed=True)
   for a,b in [(-4,7),(3,9)]:poly(d,[(a,b),(a+7,b+7),(a+3,b+7)]);poly(d,[(a+7,b+7),(a+7,b+3)])
 for n,(x,y,r,length,label) in enumerate(pins,1):
  p=d.new('PIN',dict(**schitem(d),display=True,x=x,y=y,length=length,rotation=r,color=None,pinShape='NONE'))
  for k,v in [('Pin Name',label),('Pin Number',str(n)),('Pin Type','PASSIVE')]:sa(d,p,k,v,x,y,10)
 return d

def pcitem(d,l):return dict(partitionId='',groupId=0,layerId=l,locked=False,zIndex=len(d.rows)+1)
def track(d,net,pts,width=12,layer=1):
 for (a,b),(c,e) in zip(pts,pts[1:]):
  assert (a,b)!=(c,e) and (a==c or b==e or abs(abs(c-a)-abs(e-b))<1e-7),(net,a,b,c,e)
  d.new('LINE',dict(**pcitem(d,layer),netName=net,startX=a,startY=b,endX=c,endY=e,width=width))
def silk(d,pts,w=6):
 d.new('POLY',dict(**pcitem(d,3),width=w,netName='',path=[*pts[0],'L',*(u for xy in pts[1:] for u in xy)],polyType='NORMAL'))
def pf(d,key,x,y,txt,size=32):
 return dict(**pcitem(d,3),x=x,y=y,fontFamily='default',fontSize=size,strokeWidth=max(5,round(size*.14)),bold=False,italic=False,origin='CENTER_MIDDLE',angle=0,reverse=False,expansion=0,mirror=False)
def string(d,x,y,txt,size=32):d.new('STRING',dict(**pf(d,'',x,y,txt,size),text=txt))
def footprint(t):
 d=Doc('FOOTPRINT',footprint_id(t));d.meta(title=FNAME[t],source='',description='TraceKey / '+FNAME[t],tags=['TraceKey'])
 for typ,k,v in DEFAULTS:
  if typ in ('CANVAS','LAYER','ACTIVE_LAYER'):d.new(typ,v,k)
 count=8 if t=='J' else 2
 for n in range(1,count+1):
  hdr=t=='J'; isled=t=='D';x=(n-1)*100-350 if hdr else (1 if n==2 else -1)*(46.26 if isled else 40)
  shape=dict(padType='RECT',width=70 if hdr else (49.2126 if isled else 40),height=70 if hdr else (43.3071 if isled else 50),radius=0)
  if hdr and n>1:shape=dict(padType='ELLIPSE',width=70,height=70)
  hole=dict(holeType='ROUND',width=42,height=42) if hdr else None
  d.new('PAD',dict(**pcitem(d,12 if hdr else 1),centerX=x,centerY=0,netName='',num=str(n),padAngle=0,hole=hole,defaultPad=shape,specialPad=[],padOffsetX=0,padOffsetY=0,relativeAngle=0,plated=True,padType='NORMAL',topSolderExpansion=None,bottomSolderExpansion=None,topPasteExpansion=0 if hdr else None,bottomPasteExpansion=0 if hdr else None,connectMode=None,spokeSpace=None,spokeWidth=None,spokeAngle=None,unusedInnerLayers=[],padLen=0),padid(t,n))
 if t=='J':
  silk(d,[(-403,-53),(403,-53),(403,53),(-403,53),(-403,-53)])
  silk(d,[(-300,-53),(-300,53)])
 else:
  for y in (-37,37):silk(d,[(-55,y),(55,y)])
  if t=='D':silk(d,[(-88,-37),(-88,37)],9)
 return d

def sourcing(v):
 maker,mpn,part={
  '1k':('UNI-ROYAL','0805W8F1001T5E','C17513'),
  '10k':('UNI-ROYAL','0805W8F1002T5E','C38522'),
  '3.30k':('UNI-ROYAL','0805W8F3301T5E','C26010'),
  '15.0k':('UNI-ROYAL','0805W8F1502T5E','C17475'),
  '100nF':('Samsung Electro-Mechanics','CL21B104KBCNNNC','C1711'),
  'RED':('Kingbright','APT2012SURCK','C5875730'),
  '1x8':('JMEconn','2.54x2.5 1x8P PA6.0 PC3.0 L11.6','C55829679')
 }[v]
 return {'Manufacturer':maker,'Manufacturer Part':mpn,'LCSC Candidate':part}

def device(t,v):
 d=Doc('DEVICE',device_id(t,v));a={'Name':v,'Value':v,'Designator':t+'?','Symbol':symbol_id(t),'Footprint':footprint_id(t),'Add into BOM':'yes','Convert to PCB':'yes'}
 if t=='R':a.update(Tolerance='1%')
 if t=='C':a.update(Tolerance='10%',Dielectric='X7R')
 a.update(sourcing(v))
 d.meta(title=SNAME[t]+'-'+v,tags=['TraceKey'],source='',images=[],attributes=a);return d

def bindings(t,v):
 out={}
 for key,name,u in [('Device',SNAME[t]+'-'+v,device_id(t,v)),('Footprint',FNAME[t],footprint_id(t)),('Symbol',SNAME[t],symbol_id(t))]:
  out[key+'Name']=compact(dict(uuid=u,name=name,source=''));out[key+'s']='[]'
 return out

def properties(ref,v):
 t=ref[0];data={'Symbol':symbol_id(t),'Footprint':footprint_id(t),'Device':device_id(t,v),'Designator':ref,'Value':v,'Name':v,'Unique ID':'tk'+uid('link:'+ref),'Add into BOM':'yes','Convert to PCB':'yes'}
 if t=='R':data['Tolerance']='1%'
 if t=='C':data.update(Tolerance='10%',Dielectric='X7R')
 data.update(sourcing(v));return data

def layout(tag):
 code='101' if tag[0]=='A' else '011';rv='3.30k' if tag[-1]=='S' else '15.0k'
 parts={'J1':('1x8',JNET,(750,120,0),(280,160)),
        'R4':('10k',('3V3','SKU'),(1000,470,270),(1000,565)),
        'R5':(rv,('SKU','GND'),(1145,425,270),(1145,535)),
        'C1':('100nF',('3V3','GND'),(345,310,180),(340,390)),
        'C2':('100nF',('SKU','GND'),(1310,425,270),(1310,535)),
        'R6':('1k',('3V3','LED_A'),(315,570,180),(315,492)),
        'D1':('RED',('GND','LED_A'),(155,570,0),(155,492))}
 for i,b in enumerate(code):parts['R'+str(i+1)]=('1k',('ID'+str(2-i),'3V3' if b=='1' else 'GND'),(540+i*150,470,90),(540+i*150,356))
 return code,parts

def board(h,parts,tag,code):
 d=h.board
 for t,k,a in DEFAULTS:
  if t=='PRIMITIVE' and 'display' not in a:a=dict(a,display=True)
  if t=='PREFERENCE':a=dict(a,preferenceConfig={})
  d.new(t,a,k)
 for net in ['',*sorted({q for v,ns,p,sp in parts.values() for q in ns})]:d.new('NET',dict(netType=None,specialColor=None,retLine=True,differentialName=None,isPositiveNet=False,equalLengthGroupName=None),compact(['NET',net]))
 d.new('POLY',dict(**pcitem(d,11),width=6,netName='',path=[0,0,'L',1500,0,1500,780,1420,860,0,860,0,0],polyType='BOARD_OUTLINE'))
 for ref,(v,ns,(x,y,angle),(tx,ty)) in parts.items():
  t=ref[0];props=properties(ref,v);attrs=bindings(t,v);attrs.update({'Unique ID':props['Unique ID'],'Group ID':'','Channel ID':'$1I'+str(['J1','R1','R2','R3','R4','R5','C2','C1','D1','R6'].index(ref)+1),'Reuse Block':''})
  cid=d.new('COMPONENT',dict(**pcitem(d,1),x=x,y=y,angle=angle,attrs=attrs,footprintPrimitives=True),uid('pcb:'+ref))
  for n,nm in enumerate(ns,1):d.new('PAD_NET',dict(partitionId='',padNet=nm,padLen=0),compact(['PAD_NET',cid,str(n),padid(t,n)]))
  for i,(k,value) in enumerate(props.items()):
   show=k=='Designator';d.new('ATTR',dict(**pf(d,k,tx if show else None,ty if show else None,value,33),parentId=cid,key=k,value=value,keyVisible=False,valueVisible=show),cid+uid('pattr:'+k))
 def top(n,*ps):track(d,n,ps,18 if n in ('3V3','GND') else 12)
 def bot(n,*ps):track(d,n,ps,18,2)
 # Top-side programming links and supply rail. One fixed ground via between R1/R2.
 d.new('VIA',dict(partitionId='',groupId=0,locked=False,netName='GND',ruleName='',centerX=615,centerY=585,holeDiameter=14,viaDiameter=28,viaType='NORMAL',topSolderExpansion=None,bottomSolderExpansion=None))
 top('3V3',(500,120),(500,195),(385,310),(385,540),(355,570),(355,590),(405,640),(540,640),(690,640),(840,640),(960,640),(1000,600),(1000,510))
 for i,b in enumerate(code):
  x=540+i*150;pin=600+i*100;dx=abs(pin-x)
  top('ID'+str(2-i),(pin,120),(pin,255),(x,255+dx),(x,430))
  if b=='1':top('3V3',(x,510),(x,640))
  else:top('GND',(x,510),(615,585))
 top('LED_A',(201.26,570),(275,570));top('GND',(400,120),(305,215),(305,310),(210,310),(108.74,411.26),(108.74,570))
 top('SKU',(900,120),(900,245),(1000,345),(1000,430),(1035,465),(1145,465),(1310,465))
 top('GND',(1100,120),(1100,260),(1145,305),(1145,385),(1310,385))
 bot('GND',(400,120),(400,520),(465,585),(615,585),(1035,585),(1100,520),(1100,120))
 bot('3V3',(500,120),(500,180),(550,230),(950,230),(1000,180),(1000,120))
 # Fabrication markings deliberately encode board revision but never the assembly SKU.
 string(d,366,757,'TRACEKEY',72);string(d,900,758,'FIXTURE   /   01',37);string(d,1284,757,'REV '+tag[0],52)
 silk(d,[(55,695),(1375,695),(1423,743)],7);silk(d,[(618,723),(618,795)],7);silk(d,[(1145,723),(1145,795)],7)
 for i,b in enumerate(code):
  x=1178+69*i
  if b=='1':
   for z in range(x-14,x+15,7):silk(d,[(z,608),(z,654)],7)
  else:silk(d,[(x-14,607),(x+14,607),(x+14,655),(x-14,655),(x-14,607)],6)
 string(d,1400,633,code,33);string(d,84,652,'K',29)
 string(d,165,98,'3V3 ONLY',33);string(d,1340,127,'READ',42);string(d,1340,70,'HI-Z',28)
 for i,nm in enumerate(JNET):string(d,400+100*i,218,nm,29)
 silk(d,[(308,94),(330,116),(308,138),(308,94)],6);string(d,273,101,'1',27)
 silk(d,[(1230,48),(1230,224),(1440,224)],6);string(d,1190,120,'8',30)
 # Bottom pin numbers are mirrored for reading from the solder side. Keep the two faces unambiguous.
 for i in range(8):
  z=pf(d,'',400+100*i,42,str(i+1),31);z.update(layerId=4,mirror=True,text=str(i+1));d.new('STRING',z)
 d.new('POLY',dict(**pcitem(d,4),width=7,netName='',path=[306,95,'L',331,120,306,145,306,95],polyType='NORMAL'))

def schematic(h,parts,tag,code):
 d=h.sheet;d.rows[0][2]['source']=''
 ink='#123A59';blue='#006689';sea='#007974';gray='#41637A';rim='#81AABB';warn='#A14E1D'
 def text(x,y,s,z=13,c=gray,a='LEFT_MIDDLE',b=False):st(d,x,y,s,z,c,a,b)
 def frame(x,y,X,Y,title):
  rect(d,x,y,X,Y,rim,1);poly(d,[(x,Y-39),(X,Y-39)],rim,1);text(x+16,Y-20,title,16,sea,b=True)
 rect(d,0,0,1100,680,ink,2);poly(d,[(0,592),(1100,592)],ink,2)
 text(26,642,'TRACEKEY',32,ink,b=True);text(27,610,'JLC-RELEASEGUARD     /     HARDWARE WITNESS',12,sea,b=True)
 text(670,643,'PCB REV.  '+tag[0]+'     /     ID  '+code,19,ink,b=True);text(670,613,'ASSEMBLY  '+tag[-1]+'     /     R5  '+parts['R5'][0]+'  1%',15,blue)
 text(1068,642,tag,26,sea,'RIGHT_MIDDLE',True);text(1068,613,'01 / 01',13,gray,'RIGHT_MIDDLE')
 frame(24,87,260,570,'01   /   INTERFACE');frame(280,236,588,570,'02   /   COPPER ID');frame(608,236,1076,570,'03   /   SKU SENSE');frame(280,87,1076,216,'04   /   POWER   +   STATUS')
 text(48,129,'2.54 mm    /    1 x 8',14);text(48,106,'Pin 1  =  GND',13,blue)
 text(303,263,'ID2 : ID1 : ID0    =    '+code,15,sea,b=True)
 text(630,275,'READ   /   SKU = V(SKU) / V(3V3)',14,sea,b=True);text(630,252,'Measure after settling. No push-pull drive.',13)
 text(28,55,'3.3 V ONLY    /    CURRENT-LIMITED FIXTURE    /    HIGH-IMPEDANCE INPUTS',15,warn,b=True)
 text(28,26,'R1 - R6 : 1%     |     C1, C2 : X7R     |     D1 : pin 1 = K, pin 2 = A     |     Fit a keyed guide before power-on.',13)
 text(1073,54,'TRACEKEY    /    1.0',15,ink,'RIGHT_MIDDLE',True);text(1073,26,'DUAL-LAYER   •   0805',12,gray,'RIGHT_MIDDLE')
 def wire(x,y,X,Y,nm,side='L'):
  wid=d.new('WIRE',dict(groupId='',locked=False,zIndex=len(d.rows)+1));d.new('LINE',dict(lineGroup=wid,startX=x,startY=y,endX=X,endY=Y,yAxisDirection='up',**pen()))
  tx=(x+X)/2 if side=='C' else X+(-4 if side=='L' else 4);ty=Y+12 if side=='C' else Y
  sa(d,wid,'NET',nm,tx,ty,14,{'L':'RIGHT_MIDDLE','R':'LEFT_MIDDLE','C':'CENTER_MIDDLE'}[side],True,blue)
 def component(ref,x,y,left=45,right=45):
  t=ref[0];v,ns,_,_=parts[ref];c=d.new('COMPONENT',dict(**schitem(d),partId=part(t),x=x,y=y,rotation=180 if ref=='R6' else 0,isMirror=False,attrs=bindings(t,v)),uid('sch:'+ref))
  for k,val in properties(ref,v).items():
   if k=='Designator':sa(d,c,k,val,x-6 if t=='J' else x,y+(185 if t=='J' else (26 if t=='D' else 19)),15,'CENTER_MIDDLE',True,ink)
   elif k=='Value' and t!='J':sa(d,c,k,val,x,y-19,14,'CENTER_MIDDLE',True,sea)
   else:sa(d,c,k,val)
  if t=='J':
   for i,nm in enumerate(ns):wire(x+35,y+140-40*i,x+100,y+140-40*i,nm,'R')
  else:
   if ref=='R6':ns=ns[::-1]
   if left:wire(x-20,y,x-20-left,y,ns[0])
   if right:wire(x+20,y,x+20+right,y,ns[1],'R')
 component('J1',80,330)
 for i in range(3):component('R'+str(i+1),430,475-i*80,60,60)
 component('R4',755,460,55,0);component('R5',935,460,0,55);wire(775,460,915,460,'SKU','C')
 component('C2',935,360,70,55);text(631,374,'C2   /   INPUT FILTER',14,blue,b=True);text(631,349,'100 nF  to  GND',13)
 component('C1',430,130,60,60);component('D1',755,130,55,0);component('R6',935,130,0,55);wire(775,130,915,130,'LED_A','C')

def generate(tag):
 assert tag in ('A-S','A-L','B-S','B-L');h=Pack(OUT,'TraceKey-'+tag);code,parts=layout(tag)
 libs=[symbol(t) for t in 'RCDJ']+[footprint(t) for t in 'RCDJ']+[device(t,v) for t,v in sorted(set((r[0],p[0]) for r,p in parts.items()))]
 schematic(h,parts,tag,code);board(h,parts,tag,code);h.commit(''.join(d.text() for d in libs))
 for path in (h.sch,h.pcb,h.cfg):path.write_bytes(path.read_bytes().replace(b'\r\n',b'\n'))
 print(tag,h.sch.stat().st_size,h.pcb.stat().st_size,Counter(t for t,k,v in h.board.rows if t in ('COMPONENT','PAD_NET','LINE','ARC','VIA')));return h

if __name__ == '__main__':
    if OUT.exists():
        raise SystemExit(f'Output already exists; keep or rename it before rebuilding: {OUT}')
    for tag in ('A-S', 'A-L', 'B-S', 'B-L'):
        generate(tag)
    print('Output:', OUT)
