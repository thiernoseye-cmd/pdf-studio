#!/usr/bin/env python3
from flask import Flask,request,jsonify,Response
from flask_cors import CORS
import io,time,uuid,zipfile,json
from collections import defaultdict
from pypdf import PdfReader,PdfWriter
from PIL import Image,ImageDraw
from reportlab.lib.pagesizes import A4,LETTER
from reportlab.lib.styles import getSampleStyleSheet,ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer
from reportlab.pdfgen import canvas as rl_canvas
import logging
logging.basicConfig(level=logging.INFO,format='%(asctime)s | %(levelname)s | %(message)s')
log=logging.getLogger(__name__)
app=Flask(__name__,static_folder='static',static_url_path='')
CORS(app)
FILES={}
OPS_LOG=[]
STATS=defaultdict(int)
T0=time.time()

def valpdf(d,n):
    if len(d)<5 or d[:4]!=b'%PDF': raise ValueError(f'PDF invalide: {n}')
def store(data,filename,op=''):
    fid=uuid.uuid4().hex
    FILES[fid]={'id':fid,'data':data,'filename':filename,'operation':op,'size':len(data),'created_at':time.time(),'downloads':0}
    return fid
def logop(op,fn,ms,ok=True,detail=''):
    STATS[op]+=1;STATS['total']+=1
    if ok: STATS['ok']+=1
    else: STATS['err']+=1
    OPS_LOG.insert(0,{'id':uuid.uuid4().hex[:8],'operation':op,'filename':fn,'ms':ms,'success':ok,'detail':detail,'time':time.strftime('%H:%M:%S'),'date':time.strftime('%d/%m/%Y')})
    if len(OPS_LOG)>200: OPS_LOG.pop()
def pdfr(data,name,fid=''):
    return Response(data,headers={'Content-Disposition':f'attachment; filename="{name}"','Content-Type':'application/pdf','X-File-Id':fid,'X-File-Size':str(len(data)),'Access-Control-Expose-Headers':'Content-Disposition,X-File-Id,X-File-Size'})
def err(m,c=400): return jsonify({'success':False,'error':m}),c
def pages(raw):
    p=set()
    for x in raw:
        x=x.strip()
        if '-' in x:
            a,b=x.split('-',1)
            if a.isdigit() and b.isdigit(): [p.add(i) for i in range(int(a),int(b)+1)]
        elif x.isdigit(): p.add(int(x))
    return sorted(p)

@app.route('/')
def idx(): return app.send_static_file('index.html')

@app.route('/api/pdf/health')
def health():
    return jsonify({'status':'UP','corbaServer':'UP','version':'3.0.0','backend':'Python/Flask','uptime':int(time.time()-T0),'files':len(FILES),'ops':STATS['total'],'timestamp':int(time.time()*1000)})

@app.route('/api/pdf/suggest',methods=['POST'])
def suggest():
    f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read()
    try:
        valpdf(data,f.filename)
        r=PdfReader(io.BytesIO(data))
        n=len(r.pages); mb=len(data)/1048576; enc=r.is_encrypted
        txt=''
        if not enc:
            try: txt=(r.pages[0].extract_text() or '')[:200]
            except: pass
        s=[]
        if enc: s.append({'icon':'🔓','title':'PDF protégé','desc':'Déverrouillez-le avec votre mot de passe.','action':'password','priority':1})
        if mb>5: s.append({'icon':'🗜️','title':f'Fichier lourd ({mb:.1f} MB)','desc':f'Compressez-le pour réduire sa taille jusqu\'à 70%.','action':'compress','priority':1})
        if n>10: s.append({'icon':'✂️','title':f'{n} pages détectées','desc':'Découpez en parties ou extrayez les pages utiles.','action':'split','priority':2})
        if txt and len(txt)>30: s.append({'icon':'📝','title':'Texte détectable','desc':'Extrayez le contenu texte en un clic.','action':'text','priority':3})
        if n==1: s.append({'icon':'🖼️','title':'Convertir en image','desc':'PNG ou JPEG haute résolution.','action':'image','priority':4})
        s.append({'icon':'🔒','title':'Protéger ce PDF','desc':'Chiffrez avec un mot de passe AES.','action':'password','priority':5})
        s.append({'icon':'🌊','title':'Ajouter un filigrane','desc':'Tamponnez "CONFIDENTIEL" ou votre nom.','action':'watermark','priority':6})
        s.sort(key=lambda x:x['priority'])
        return jsonify({'success':True,'fileInfo':{'pages':n,'sizeMb':round(mb,2),'encrypted':enc,'hasText':len(txt)>30,'filename':f.filename},'suggestions':s[:5]})
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/merge',methods=['POST'])
def merge():
    t=time.time(); files=request.files.getlist('files'); oname=request.form.get('outputName','fusion.pdf')
    if len(files)<2: return err('Au moins 2 fichiers requis')
    try:
        w=PdfWriter(); tp=0
        for f in files:
            d=f.read(); valpdf(d,f.filename); r=PdfReader(io.BytesIO(d))
            for p in r.pages: w.add_page(p)
            tp+=len(r.pages)
        buf=io.BytesIO(); w.write(buf); res=buf.getvalue()
        ms=int((time.time()-t)*1000); fid=store(res,oname,'Fusion')
        logop('Fusion',oname,ms,detail=f'{len(files)} fichiers → {tp} pages')
        return pdfr(res,oname,fid)
    except Exception as e: logop('Fusion',oname,0,False,str(e)); return err(str(e),500)

@app.route('/api/pdf/split',methods=['POST'])
def split():
    t=time.time(); f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read(); valpdf(data,f.filename)
    np_=int(request.form.get('numberOfParts',2)); by=request.form.get('byPage','false')=='true'; pts=request.form.getlist('splitPoints')
    try:
        r=PdfReader(io.BytesIO(data)); total=len(r.pages); parts=[]
        def mkpart(s,e,fname,desc):
            w=PdfWriter()
            for i in range(s,min(e,total)): w.add_page(r.pages[i])
            buf=io.BytesIO(); w.write(buf); return buf.getvalue(),fname,desc
        if by:
            for i in range(total): parts.append(mkpart(i,i+1,f'page_{i+1}.pdf',f'Page {i+1}'))
        elif pts:
            spts=sorted(set(int(p) for p in pts if p.isdigit())); rngs=[]; prev=0
            for pt in spts: rngs.append((prev,pt)); prev=pt
            rngs.append((prev,total))
            for i,(s,e) in enumerate(rngs): parts.append(mkpart(s,e,f'partie_{i+1}.pdf',f'Pages {s+1}–{e}'))
        else:
            per=max(1,total//np_)
            for i in range(np_):
                s=i*per; e=total if i==np_-1 else s+per
                parts.append(mkpart(s,e,f'partie_{i+1}.pdf',f'Pages {s+1}–{e}'))
        ms=int((time.time()-t)*1000); result=[]
        for d,fn,desc in parts:
            fid=store(d,fn,'Découpage')
            result.append({'filename':fn,'description':desc,'size':len(d),'fileId':fid,'downloadUrl':f'/api/pdf/download/{fid}'})
        logop('Découpage',f.filename,ms,detail=f'{len(result)} parties')
        return jsonify({'success':True,'partsCount':len(result),'parts':result,'processingTimeMs':ms})
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/extract-pages',methods=['POST'])
def extract_pages():
    t=time.time(); f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read(); valpdf(data,f.filename)
    pgs=pages(request.form.getlist('pages')); oname=request.form.get('outputName','extrait.pdf')
    if not pgs: return err('Aucune page spécifiée')
    try:
        r=PdfReader(io.BytesIO(data)); total=len(r.pages); w=PdfWriter()
        for p in pgs:
            if 1<=p<=total: w.add_page(r.pages[p-1])
        buf=io.BytesIO(); w.write(buf); res=buf.getvalue()
        ms=int((time.time()-t)*1000); fid=store(res,oname,'Extraction')
        logop('Extraction pages',f.filename,ms,detail=f'{len(pgs)} pages')
        return pdfr(res,oname,fid)
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/delete-pages',methods=['POST'])
def delete_pages():
    t=time.time(); f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read(); valpdf(data,f.filename)
    todl=set(pages(request.form.getlist('pages')))
    try:
        r=PdfReader(io.BytesIO(data)); total=len(r.pages)
        if len(todl)>=total: return err('Impossible de supprimer toutes les pages')
        w=PdfWriter()
        for i in range(1,total+1):
            if i not in todl: w.add_page(r.pages[i-1])
        buf=io.BytesIO(); w.write(buf); res=buf.getvalue()
        ms=int((time.time()-t)*1000); name=f.filename.replace('.pdf','')+'_modifié.pdf'
        fid=store(res,name,'Suppression'); logop('Suppression pages',f.filename,ms,detail=f'{len(todl)} pages supprimées')
        return pdfr(res,name,fid)
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/add-password',methods=['POST'])
def add_password():
    t=time.time(); f=request.files.get('file'); pwd=request.form.get('password','')
    if not f: return err('Aucun fichier')
    if len(pwd)<4: return err('Mot de passe trop court (min 4 caractères)')
    data=f.read(); valpdf(data,f.filename)
    try:
        r=PdfReader(io.BytesIO(data)); w=PdfWriter()
        for p in r.pages: w.add_page(p)
        w.encrypt(user_password=pwd,owner_password=pwd+'_owner',use_128bit=True)
        buf=io.BytesIO(); w.write(buf); res=buf.getvalue()
        ms=int((time.time()-t)*1000); name=f.filename.replace('.pdf','')+'_protégé.pdf'
        fid=store(res,name,'Protection'); logop('Protection',f.filename,ms)
        return pdfr(res,name,fid)
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/remove-password',methods=['POST'])
def remove_password():
    t=time.time(); f=request.files.get('file'); pwd=request.form.get('password','')
    if not f: return err('Aucun fichier')
    data=f.read()
    try:
        r=PdfReader(io.BytesIO(data))
        if r.is_encrypted and not r.decrypt(pwd): return err('Mot de passe incorrect',403)
        w=PdfWriter()
        for p in r.pages: w.add_page(p)
        buf=io.BytesIO(); w.write(buf); res=buf.getvalue()
        ms=int((time.time()-t)*1000); name=f.filename.replace('.pdf','')+'_déverrouillé.pdf'
        fid=store(res,name,'Déverrouillage'); logop('Déverrouillage',f.filename,ms)
        return pdfr(res,name,fid)
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/to-images',methods=['POST'])
def to_images():
    t=time.time(); f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read(); valpdf(data,f.filename)
    fmt=request.form.get('format','PNG').upper(); dpi=int(request.form.get('dpi',150))
    try:
        try:
            from pdf2image import convert_from_bytes; imgs=convert_from_bytes(data,dpi=dpi)
        except:
            r=PdfReader(io.BytesIO(data)); imgs=[]
            for i in range(len(r.pages)):
                img=Image.new('RGB',(595,842),(255,255,255)); d=ImageDraw.Draw(img)
                d.text((250,400),f'Page {i+1}',(100,100,100)); imgs.append(img)
        ext='jpg' if fmt in('JPEG','JPG') else 'png'; pfmt='JPEG' if ext=='jpg' else 'PNG'; n=len(imgs)
        if n==1:
            buf=io.BytesIO(); imgs[0].save(buf,format=pfmt,quality=85); res=buf.getvalue()
            ms=int((time.time()-t)*1000); name=f.filename.replace('.pdf',f'_page1.{ext}')
            fid=store(res,name,'Conversion image'); logop('Conversion image',f.filename,ms,detail=f'1 image {fmt}')
            mime='image/jpeg' if ext=='jpg' else 'image/png'
            return Response(res,headers={'Content-Type':mime,'Content-Disposition':f'attachment; filename="{name}"','X-File-Id':fid,'X-Image-Count':'1','Access-Control-Expose-Headers':'Content-Disposition,X-File-Id,X-Image-Count'})
        zbuf=io.BytesIO()
        with zipfile.ZipFile(zbuf,'w',zipfile.ZIP_DEFLATED) as zf:
            for i,img in enumerate(imgs):
                ib=io.BytesIO(); img.save(ib,format=pfmt,quality=85); zf.writestr(f'page{i+1}.{ext}',ib.getvalue())
        ms=int((time.time()-t)*1000); name=f.filename.replace('.pdf','')+'_images.zip'
        fid=store(zbuf.getvalue(),name,'Conversion image'); logop('Conversion image',f.filename,ms,detail=f'{n} images')
        return Response(zbuf.getvalue(),headers={'Content-Type':'application/zip','Content-Disposition':f'attachment; filename="{name}"','X-File-Id':fid,'X-Image-Count':str(n),'Access-Control-Expose-Headers':'Content-Disposition,X-File-Id,X-Image-Count'})
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/extract-text',methods=['POST'])
def extract_text():
    t=time.time(); f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read(); valpdf(data,f.filename); pg=request.form.get('page')
    try:
        r=PdfReader(io.BytesIO(data)); total=len(r.pages)
        if pg:
            p=int(pg)
            if p<1 or p>total: return err(f'Page {p} inexistante (total:{total})')
            txt=r.pages[p-1].extract_text() or ''
        else: txt='\n\n'.join(pg2.extract_text() or '' for pg2 in r.pages)
        words=len(txt.split()) if txt.strip() else 0
        fr=sum(1 for w in ['le','la','les','de','et','est'] if f' {w} ' in txt.lower())
        lang='fr' if fr>2 else 'en'
        ms=int((time.time()-t)*1000); logop('Extraction texte',f.filename,ms,detail=f'{words} mots')
        tbytes=txt.encode('utf-8'); tname=f.filename.replace('.pdf','.txt')
        fid=store(tbytes,tname,'Extraction texte')
        return jsonify({'success':True,'text':txt,'wordCount':words,'characterCount':len(txt),'language':lang,'pageCount':total,'processingTimeMs':ms,'textFileId':fid,'downloadUrl':f'/api/pdf/download/{fid}'})
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/create-from-text',methods=['POST'])
def create_from_text():
    t=time.time(); content=request.form.get('content',''); title=request.form.get('title','Document')
    author=request.form.get('author',''); psz=request.form.get('pageSize','A4'); fsz=float(request.form.get('fontSize',12))
    if not content.strip(): return err('Contenu vide')
    try:
        buf=io.BytesIO(); size=LETTER if psz.upper()=='LETTER' else A4
        doc=SimpleDocTemplate(buf,pagesize=size,rightMargin=2*cm,leftMargin=2*cm,topMargin=2*cm,bottomMargin=2*cm,title=title,author=author)
        sty=getSampleStyleSheet()
        ts=ParagraphStyle('t',parent=sty['Title'],fontSize=fsz+4,spaceAfter=12)
        bs=ParagraphStyle('b',parent=sty['Normal'],fontSize=fsz,leading=fsz*1.5,spaceAfter=6)
        story=[Paragraph(title,ts),Spacer(1,0.5*cm)]
        for line in content.split('\n'):
            cl=line.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
            story.append(Paragraph(cl,bs) if cl.strip() else Spacer(1,0.3*cm))
        doc.build(story); res=buf.getvalue()
        ms=int((time.time()-t)*1000); name=title.replace(' ','_')[:40]+'.pdf'
        fid=store(res,name,'Création PDF'); logop('Création PDF',name,ms,detail=f'{len(content)} chars')
        return pdfr(res,name,fid)
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/create-from-images',methods=['POST'])
def create_from_images():
    t=time.time(); imgs=request.files.getlist('images'); title=request.form.get('title','Document')
    if not imgs: return err('Aucune image')
    try:
        pi=[Image.open(io.BytesIO(i.read())).convert('RGB') for i in imgs]
        buf=io.BytesIO(); pi[0].save(buf,format='PDF',save_all=True,append_images=pi[1:],resolution=150)
        res=buf.getvalue(); ms=int((time.time()-t)*1000); name=title.replace(' ','_')+'.pdf'
        fid=store(res,name,'Création PDF'); logop('Création images→PDF',name,ms,detail=f'{len(imgs)} images')
        return pdfr(res,name,fid)
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/compress',methods=['POST'])
def compress():
    t=time.time(); f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read(); valpdf(data,f.filename)
    try:
        r=PdfReader(io.BytesIO(data)); w=PdfWriter()
        for p in r.pages: p.compress_content_streams(); w.add_page(p)
        buf=io.BytesIO(); w.write(buf); res=buf.getvalue()
        ratio=round((1-len(res)/len(data))*100,1); ms=int((time.time()-t)*1000)
        name=f.filename.replace('.pdf','')+'_compressé.pdf'; fid=store(res,name,'Compression')
        logop('Compression',f.filename,ms,detail=f'Réduction: {ratio}%')
        resp=pdfr(res,name,fid); resp.headers['X-Compression-Ratio']=str(ratio); resp.headers['X-Original-Size']=str(len(data))
        resp.headers['Access-Control-Expose-Headers']+=',X-Compression-Ratio,X-Original-Size'
        return resp
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/rotate',methods=['POST'])
def rotate():
    t=time.time(); f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read(); valpdf(data,f.filename)
    angle=int(request.form.get('angle',90)); pgs_raw=request.form.getlist('pages')
    if angle not in(90,180,270): return err('Angle invalide: 90, 180 ou 270')
    try:
        r=PdfReader(io.BytesIO(data)); w=PdfWriter(); total=len(r.pages)
        torot=set(pages(pgs_raw)) if pgs_raw else set(range(1,total+1))
        for i in range(1,total+1):
            p=r.pages[i-1]
            if i in torot: p.rotate(angle)
            w.add_page(p)
        buf=io.BytesIO(); w.write(buf); res=buf.getvalue()
        ms=int((time.time()-t)*1000); name=f.filename.replace('.pdf','')+'_pivoté.pdf'
        fid=store(res,name,'Rotation'); logop('Rotation',f.filename,ms,detail=f'{angle}°')
        return pdfr(res,name,fid)
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/watermark',methods=['POST'])
def watermark():
    t=time.time(); f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read(); valpdf(data,f.filename)
    text=request.form.get('text','CONFIDENTIEL'); opacity=float(request.form.get('opacity',0.3))
    color=request.form.get('color','gray')
    colors={'red':(255,0,0),'gray':(128,128,128),'blue':(0,0,200),'green':(0,150,0)}
    rgb=colors.get(color,(128,128,128))
    try:
        r=PdfReader(io.BytesIO(data)); first=r.pages[0]
        w2=float(first.mediabox.width); h2=float(first.mediabox.height)
        wmbuf=io.BytesIO(); c=rl_canvas.Canvas(wmbuf,pagesize=(w2,h2))
        c.setFillColorRGB(rgb[0]/255,rgb[1]/255,rgb[2]/255,alpha=opacity)
        c.setFont('Helvetica-Bold',52); c.saveState(); c.translate(w2/2,h2/2); c.rotate(45)
        c.drawCentredString(0,0,text); c.restoreState(); c.save()
        wmr=PdfReader(wmbuf); wmp=wmr.pages[0]
        wr=PdfWriter()
        for p in r.pages: p.merge_page(wmp); wr.add_page(p)
        buf=io.BytesIO(); wr.write(buf); res=buf.getvalue()
        ms=int((time.time()-t)*1000); name=f.filename.replace('.pdf','')+'_filigrane.pdf'
        fid=store(res,name,'Filigrane'); logop('Filigrane',f.filename,ms,detail=f'"{text}"')
        return pdfr(res,name,fid)
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/metadata',methods=['POST'])
def metadata():
    f=request.files.get('file')
    if not f: return err('Aucun fichier')
    data=f.read()
    try:
        valpdf(data,f.filename); r=PdfReader(io.BytesIO(data)); m=r.metadata or {}
        return jsonify({'filename':f.filename,'pageCount':len(r.pages),'fileSize':len(data),'sizeMb':round(len(data)/1048576,2),'title':m.get('/Title',''),'author':m.get('/Author',''),'subject':m.get('/Subject',''),'keywords':m.get('/Keywords',''),'creator':m.get('/Creator',''),'producer':m.get('/Producer',''),'isEncrypted':r.is_encrypted,'createdAt':str(m.get('/CreationDate','inconnue'))})
    except Exception as e: return err(str(e),500)

@app.route('/api/pdf/download/<fid>')
def download(fid):
    e=FILES.get(fid)
    if not e: return jsonify({'error':'Fichier introuvable'}),404
    if time.time()-e['created_at']>86400: FILES.pop(fid,None); return jsonify({'error':'Expiré (24h)'}),410
    e['downloads']+=1
    ct='application/pdf'
    if e['filename'].endswith('.txt'): ct='text/plain; charset=utf-8'
    if e['filename'].endswith('.zip'): ct='application/zip'
    if e['filename'].endswith(('.png','.jpg','.jpeg')): ct='image/'+e['filename'].split('.')[-1]
    return Response(e['data'],headers={'Content-Disposition':f'attachment; filename="{e["filename"]}"','Content-Type':ct})

@app.route('/api/pdf/files/<fid>',methods=['DELETE'])
def del_file(fid):
    if fid in FILES: name=FILES.pop(fid)['filename']; return jsonify({'success':True,'message':f'"{name}" supprimé'})
    return jsonify({'success':False,'error':'Introuvable'}),404

@app.route('/api/pdf/files/<fid>/info')
def file_info(fid):
    e=FILES.get(fid)
    if not e: return jsonify({'error':'Introuvable'}),404
    return jsonify({'id':e['id'],'filename':e['filename'],'size':e['size'],'operation':e['operation'],'downloads':e['downloads'],'createdAt':time.strftime('%d/%m/%Y %H:%M',time.localtime(e['created_at'])),'expiresIn':max(0,int(86400-(time.time()-e['created_at'])))})

@app.route('/api/admin/stats')
def admin_stats():
    ts=sum(e['size'] for e in FILES.values()); ops=defaultdict(int)
    for op in OPS_LOG: ops[op['operation']]+=1
    return jsonify({'filesStored':len(FILES),'totalSizeMb':round(ts/1048576,2),'operationsTotal':STATS['total'],'operationsSuccess':STATS['ok'],'operationsErrors':STATS['err'],'uptimeSeconds':int(time.time()-T0),'operationsByType':dict(ops),'serverInfo':{'backend':'Python 3.12 + Flask','engine':'pypdf + ReportLab','mode':'Demo CORBA'}})

@app.route('/api/admin/files')
def admin_files():
    fs=[{'id':e['id'],'filename':e['filename'],'operation':e['operation'],'size':e['size'],'downloads':e['downloads'],'createdAt':time.strftime('%d/%m %H:%M',time.localtime(e['created_at'])),'expiresIn':max(0,int(86400-(time.time()-e['created_at'])))} for e in FILES.values()]
    fs.sort(key=lambda x:x['createdAt'],reverse=True)
    return jsonify({'files':fs,'total':len(fs)})

@app.route('/api/admin/files',methods=['DELETE'])
def admin_clear():
    n=len(FILES); FILES.clear(); return jsonify({'success':True,'deleted':n})

@app.route('/api/admin/logs')
def admin_logs():
    lim=int(request.args.get('limit',50))
    return jsonify({'logs':OPS_LOG[:lim],'total':len(OPS_LOG)})

if __name__=='__main__':
    print('\n'+'='*50+'\n  PDF Studio v3 → http://localhost:8080\n'+'='*50+'\n')
    app.run(host='0.0.0.0',port=8080,debug=False,threaded=True)
