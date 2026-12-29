import csv, io, os
from decimal import Decimal, InvalidOperation
from datetime import date, datetime, timedelta
from functools import wraps
from django.contrib import messages
from django.conf import settings
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, FileResponse, Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST
from .excel import workbook_response
from .models import Coach, License, CoachDocument, CustomField, CustomFieldValue, AuditLog, ImportBatch, Employment, Training

NAMES=['first_name','last_name','father_name','birth_date','fin_reference','phone','email','region','club','notes']
LABELS={'first_name':'Ad','last_name':'Soyad','father_name':'Atasının adı','birth_date':'Doğum tarixi','fin_reference':'FIN','phone':'Telefon','email':'E-poçt','region':'Region','club':'Klub','notes':'Qeydlər','category':'Kateqoriya','license_number':'Lisenziya nömrəsi','title':'Ad','position':'Vəzifə','start_date':'Başlama','end_date':'Bitmə','date':'Tarix','hours':'Saat'}
TYPES=dict(CustomField.FIELD_TYPES)

def admin_required(view):
    """Admin accounts are staff; everyone else is a regular user."""
    @wraps(view)
    def wrapper(request,*args,**kwargs):
        if not request.user.is_staff: raise PermissionDenied
        return view(request,*args,**kwargs)
    return login_required(wrapper)

def audit(request, action, obj, details=None):
    AuditLog.objects.create(actor=request.user if request.user.is_authenticated else None, action=action, object_type=obj.__class__.__name__, object_id=str(obj.pk), details=details or {}, ip_address=request.META.get('REMOTE_ADDR'))

def validation_text(error):
    if not hasattr(error,'message_dict'): return ' '.join(error.messages)
    return ' '.join(f"{LABELS.get(k,'')}: {' '.join(v)}".strip(': ') for k,v in error.message_dict.items())

def check_value(field_type, value):
    if not value: return True
    try:
        if field_type=='date': date.fromisoformat(value)
        elif field_type=='number': float(value.replace(',','.'))
        elif field_type=='email': validate_email(value)
    except (ValueError, ValidationError): return False
    return True

def field_by_name(name, field_type):
    f=CustomField.objects.filter(name__iexact=name).first()
    if f:
        if not f.is_active: f.is_active=True; f.save(update_fields=['is_active'])
        return f, False
    base=slugify(name)[:80] or 'field'; slug=base; n=2
    while CustomField.objects.filter(slug=slug).exists(): slug=f'{base}-{n}'; n+=1
    return CustomField.objects.create(name=name,slug=slug,field_type=field_type if field_type in TYPES else 'text'), True

def fin_duplicate(fin, pk=None):
    return Coach.objects.filter(is_deleted=False,fin_reference__iexact=fin).exclude(pk=pk).first() if fin else None

def prepare_photo(upload):
    """Shrinks a picture so it stays small in the database."""
    from PIL import Image, ImageOps
    if upload.size > 8*1024*1024: raise ValueError
    try:
        image=ImageOps.exif_transpose(Image.open(upload)).convert('RGB')
    except Exception as error: raise ValueError from error
    image.thumbnail((600,600)); out=io.BytesIO(); image.save(out,'JPEG',quality=85)
    return ContentFile(out.getvalue())

def coach_form(request, coach=None):
    fields=list(CustomField.objects.filter(is_active=True).order_by('id'))
    def page(form, values, new_fields=(), error=None):
        rows=[{'id':f.id,'name':f.name,'type':{'phone':'tel'}.get(f.field_type,f.field_type),'value':values.get(f.id,'')} for f in fields]
        return render(request,'registry/coach_form.html',{'coach':coach,'form':form,'fields':rows,'new_fields':new_fields,'types':CustomField.FIELD_TYPES,'error':error})
    if request.method=='POST':
        data=request.POST
        entered={k:data.get(k,'').strip() for k in NAMES}
        values={f.id:data.get(f'custom_{f.id}','').strip() for f in fields}
        new_fields=[]
        if request.user.is_staff:
            for name,typ,value in zip(data.getlist('new_field_name'),data.getlist('new_field_type'),data.getlist('new_field_value')):
                if name.strip(): new_fields.append({'name':name.strip(),'type':typ,'value':value.strip()})
        def fail(error): return page(entered,values,new_fields,error)
        if not entered['first_name'] or not entered['last_name']: return fail('Ad və soyad mütləqdir.')
        try: birth=date.fromisoformat(entered['birth_date']) if entered['birth_date'] else None
        except ValueError: return fail('Doğum tarixini düzgün daxil edin.')
        if birth and not date(1900,1,1) <= birth <= timezone.localdate(): return fail('Doğum tarixini düzgün daxil edin.')
        dup=fin_duplicate(entered['fin_reference'],coach.pk if coach else None)
        if dup: return fail(f'FIN üzrə mümkün dublikat tapıldı: {dup.affa_id}. Əvvəl yoxlayın.')
        for f in fields:
            if not check_value(f.field_type,values[f.id]): return fail(f'"{f.name}" sahəsinə düzgün dəyər yazın.')
        for row in new_fields:
            if len(row['name'])>80: return fail('Yeni sahənin adı 80 simvoldan uzun ola bilməz.')
            existing=CustomField.objects.filter(name__iexact=row['name']).first()
            if not check_value(existing.field_type if existing else row['type'],row['value']): return fail(f'"{row["name"]}" sahəsinə düzgün dəyər yazın.')
        photo=None
        if request.FILES.get('photo'):
            try: photo=prepare_photo(request.FILES['photo'])
            except ValueError: return fail('Şəkil oxunmadı. 8 MB-a qədər JPG və ya PNG seçin.')
        c=get_object_or_404(Coach,pk=coach.pk) if coach else Coach(created_by=request.user)
        for k in NAMES: setattr(c,k,entered[k])
        c.birth_date=birth
        try: c.full_clean()
        except ValidationError as e: return fail(validation_text(e))
        with transaction.atomic():
            old_photo=c.photo.name if c.photo else ''
            if photo: c.photo.save(f'{os.urandom(8).hex()}.jpg',photo,save=False)
            elif data.get('remove_photo'): c.photo=''
            c.save()
            if old_photo and old_photo!=c.photo.name: c.photo.storage.delete(old_photo)
            for row in new_fields:
                f,created=field_by_name(row['name'],row['type'])
                values[f.id]=row['value']
                if created: audit(request,'custom_field_created',f)
                else: fields=[x for x in fields if x.id!=f.id]
                fields.append(f)
            for f in fields: CustomFieldValue.objects.update_or_create(coach=c,field=f,defaults={'value':values.get(f.id,'')})
        audit(request,'coach_saved',c,{'affa_id':c.affa_id})
        messages.success(request,'Məşqçi məlumatları yadda saxlanıldı.')
        return redirect('coach_detail',pk=c.pk)
    values={v.field_id:v.value for v in coach.custom_values.all()} if coach else {}
    form={k:getattr(coach,k) for k in NAMES} if coach else {}
    if coach and coach.birth_date: form['birth_date']=coach.birth_date.isoformat()
    return page(form,values)

def current_licenses():
    latest={}
    for x in License.objects.filter(coach__is_deleted=False).select_related('coach'): latest.setdefault(x.coach_id,x)
    return list(latest.values())

@login_required
def dashboard(request):
    coaches=Coach.objects.filter(is_deleted=False); licenses=current_licenses(); today=timezone.localdate()
    stats={'coaches':coaches.count(),'active':sum(x.status!='expired' for x in licenses),'expired':sum(x.status=='expired' for x in licenses),'none':coaches.filter(licenses__isnull=True).count()}
    attention=sorted((x for x in licenses if x.expiry_date<=today+timedelta(days=90)),key=lambda x:x.expiry_date)
    stats['soon']=sum(x.expiry_date>=today for x in attention)
    return render(request,'registry/dashboard.html',{'stats':stats,'attention':attention[:20],'recent':coaches.order_by('-created_at')[:5],'temporary_db':not settings.DEBUG and settings.DATABASES['default']['ENGINE'].endswith('sqlite3')})

STATUSES=[('active','Aktiv'),('expiring','30 günə bitir'),('expired','Bitib'),('none','Lisenziyasız')]

def filtered_coaches(request):
    archived=request.user.is_staff and request.GET.get('archived')=='1'
    get=lambda k: request.GET.get(k,'').strip()
    qs=Coach.objects.filter(is_deleted=archived)
    for word in get('q').split():
        qs=qs.filter(Q(affa_id__icontains=word)|Q(first_name__icontains=word)|Q(last_name__icontains=word)|Q(father_name__icontains=word)|Q(fin_reference__icontains=word)|Q(phone__icontains=word)|Q(club__icontains=word)|Q(custom_values__value__icontains=word))
    if get('region'): qs=qs.filter(region__icontains=get('region'))
    status,category=get('status'),get('category')
    if status or category:
        latest={}
        for x in License.objects.all(): latest.setdefault(x.coach_id,x)
        if status=='none': qs=qs.exclude(pk__in=latest)
        elif status in ('active','expiring','expired'): qs=qs.filter(pk__in=[k for k,x in latest.items() if x.status==status])
        if category: qs=qs.filter(pk__in=[k for k,x in latest.items() if x.category==category])
    return qs.distinct().order_by('last_name','first_name','id'), archived

@login_required
def coach_list(request):
    qs,archived=filtered_coaches(request)
    page=Paginator(qs.prefetch_related('licenses'),50).get_page(request.GET.get('page'))
    params=request.GET.copy(); params.pop('page',None)
    categories=sorted(set(License.objects.values_list('category',flat=True)))
    return render(request,'registry/coach_list.html',{'coaches':page,'page':page,'params':params.urlencode(),'q':request.GET.get('q','').strip(),'region':request.GET.get('region','').strip(),'status':request.GET.get('status',''),'category':request.GET.get('category',''),'statuses':STATUSES,'categories':categories,'archived':archived,'total':page.paginator.count})

@login_required
def coach_create(request): return coach_form(request)
@login_required
def coach_edit(request,pk): return coach_form(request,get_object_or_404(Coach,pk=pk,is_deleted=False))

ACTIONS={'coach_saved':'Məlumat yadda saxlanıldı','coach_soft_deleted':'Arxivə köçürüldü','coach_restored':'Bərpa edildi','license_issued':'Lisenziya əlavə edildi','license_updated':'Lisenziya dəyişdirildi','license_deleted':'Lisenziya silindi','document_uploaded':'Sənəd yükləndi','document_deleted':'Sənəd silindi','job_added':'İş yeri əlavə edildi','job_deleted':'İş yeri silindi','training_added':'Təlim əlavə edildi','training_deleted':'Təlim silindi'}

@login_required
def coach_detail(request,pk):
    coach=get_object_or_404(Coach,pk=pk,is_deleted=False)
    extra=coach.custom_values.filter(field__is_active=True).exclude(value='').select_related('field').order_by('field_id')
    since=timezone.localdate()-timedelta(days=3*365+1)
    hours=sum((t.hours for t in coach.trainings.filter(date__gte=since)),Decimal('0'))
    history=[]
    if request.user.is_staff:
        logs=AuditLog.objects.filter(Q(object_type='Coach',object_id=str(coach.pk))|Q(details__coach_id=coach.pk)).select_related('actor')[:15]
        history=[(x.created_at,x.actor.username if x.actor else '—',ACTIONS.get(x.action,x.action)) for x in logs]
    return render(request,'registry/coach_detail.html',{'coach':coach,'license':coach.current_license,'extra':extra,'hours':hours,'history':history})

@login_required
def coach_photo(request,pk):
    coach=get_object_or_404(Coach,pk=pk)
    if not coach.photo or (coach.is_deleted and not request.user.is_staff): raise Http404
    try: handle=coach.photo.open('rb')
    except FileNotFoundError: raise Http404
    return FileResponse(handle,content_type='image/jpeg')

def add_record(request,pk,model,keys,action):
    coach=get_object_or_404(Coach,pk=pk,is_deleted=False)
    data={k:request.POST.get(k,'').strip() for k in keys}
    for k in ('start_date','end_date'):
        if k in data: data[k]=data[k] or None
    if 'hours' in data: data['hours']=data['hours'].replace(',','.')
    item=model(coach=coach,**data)
    try:
        item.full_clean()
        if model is Employment and item.start_date and item.end_date and item.end_date<item.start_date: raise ValidationError('Bitmə tarixi başlamadan əvvəl ola bilməz.')
        if model is Training and item.date>timezone.localdate(): raise ValidationError('Təlim tarixi gələcəkdə ola bilməz.')
    except (ValidationError, InvalidOperation, ValueError, TypeError) as e:
        messages.error(request,validation_text(e) if isinstance(e,ValidationError) else 'Məlumatları düzgün daxil edin.')
    else:
        item.save(); audit(request,action,item,{'coach_id':coach.pk}); messages.success(request,'Əlavə edildi.')
    return redirect('coach_detail',pk=coach.pk)

def delete_record(request,pk,model,action):
    item=get_object_or_404(model,pk=pk); coach_id=item.coach_id
    audit(request,action,item,{'coach_id':coach_id}); item.delete()
    messages.success(request,'Silindi.'); return redirect('coach_detail',pk=coach_id)

@login_required
@require_POST
def job_add(request,pk): return add_record(request,pk,Employment,('club','position','start_date','end_date'),'job_added')
@admin_required
@require_POST
def job_delete(request,pk): return delete_record(request,pk,Employment,'job_deleted')
@login_required
@require_POST
def training_add(request,pk): return add_record(request,pk,Training,('title','date','hours'),'training_added')
@admin_required
@require_POST
def training_delete(request,pk): return delete_record(request,pk,Training,'training_deleted')

@admin_required
@require_POST
def coach_delete(request,pk):
    c=get_object_or_404(Coach,pk=pk,is_deleted=False); c.is_deleted=True; c.save(update_fields=['is_deleted','updated_at']); audit(request,'coach_soft_deleted',c); messages.success(request,'Məşqçi arxivə köçürüldü. Arxivdən bərpa etmək və ya həmişəlik silmək olar.'); return redirect('coach_list')
@admin_required
@require_POST
def coach_restore(request,pk):
    c=get_object_or_404(Coach,pk=pk,is_deleted=True)
    dup=fin_duplicate(c.fin_reference,c.pk)
    if dup:
        messages.error(request,f'Bərpa edilmədi: bu FIN aktiv reyestrdə var ({dup.affa_id}).'); return redirect('/coaches/?archived=1')
    c.is_deleted=False; c.save(update_fields=['is_deleted','updated_at']); audit(request,'coach_restored',c); messages.success(request,'Məşqçi reyestrə bərpa edildi.'); return redirect('coach_detail',pk=c.pk)
@admin_required
@require_POST
def coach_purge(request,pk):
    c=get_object_or_404(Coach,pk=pk,is_deleted=True)
    with transaction.atomic():
        audit(request,'coach_deleted',c,{'affa_id':c.affa_id,'name':c.full_name})
        for d in c.documents.all(): d.file.delete(save=False)
        if c.photo: c.photo.delete(save=False)
        c.licenses.all().delete(); c.delete()
    messages.success(request,'Məşqçi həmişəlik silindi.'); return redirect('/coaches/?archived=1')

@login_required
def license_list(request):
    status=request.GET.get('status')
    if status in ('active','expiring','expired'): licenses=[x for x in current_licenses() if x.status==status]
    else: licenses=License.objects.filter(coach__is_deleted=False).select_related('coach')
    return render(request,'registry/license_list.html',{'licenses':licenses,'status':status})

def license_form(request, lic=None):
    coaches=Coach.objects.filter(is_deleted=False).order_by('last_name','first_name')
    if request.method=='POST':
        form={k:request.POST.get(k,'').strip() for k in ('coach','category','license_number','issue_date')}
    elif lic: form={'coach':str(lic.coach_id),'category':lic.category,'license_number':lic.license_number,'issue_date':lic.issue_date.isoformat()}
    else: form={'coach':request.GET.get('coach','')}
    def page(error=None): return render(request,'registry/license_form.html',{'coaches':coaches,'form':form,'license':lic,'error':error})
    if request.method!='POST': return page()
    if not form['coach'].isdigit(): return page('Məşqçi seçin. Siyahı boşdursa, əvvəlcə məşqçi əlavə edin.')
    coach=get_object_or_404(Coach,pk=form['coach'],is_deleted=False)
    try: issued=date.fromisoformat(form['issue_date'])
    except ValueError: return page('Verilmə tarixini düzgün daxil edin.')
    if not date(1950,1,1) <= issued <= timezone.localdate(): return page('Verilmə tarixi gələcəkdə və ya 1950-dən əvvəl ola bilməz.')
    item=lic or License(created_by=request.user)
    item.coach=coach; item.category=form['category']; item.license_number=form['license_number']; item.issue_date=issued
    try: item.full_clean(exclude=['created_by'])
    except ValidationError as e: return page(validation_text(e))
    item.save()
    audit(request,'license_updated' if lic else 'license_issued',item,{'expiry_date':item.expiry_date.isoformat()})
    messages.success(request,f'Lisenziya yadda saxlanıldı. Bitmə tarixi: {item.expiry_date:%d.%m.%Y}.'); return redirect('coach_detail',pk=coach.pk)
@login_required
def license_create(request): return license_form(request)
@login_required
def license_edit(request,pk): return license_form(request,get_object_or_404(License,pk=pk,coach__is_deleted=False))
@admin_required
@require_POST
def license_delete(request,pk):
    lic=get_object_or_404(License,pk=pk); coach_id=lic.coach_id
    audit(request,'license_deleted',lic,{'coach_id':coach_id,'category':lic.category}); lic.delete()
    messages.success(request,'Lisenziya silindi.'); return redirect('coach_detail',pk=coach_id)

COLUMNS={'first_name':'first_name','ad':'first_name','last_name':'last_name','soyad':'last_name','father_name':'father_name','atasının adı':'father_name','ata adı':'father_name','birth_date':'birth_date','doğum tarixi':'birth_date','fin_reference':'fin_reference','fin':'fin_reference','phone':'phone','telefon':'phone','email':'email','e-poçt':'email','region':'region','club':'club','klub':'club','notes':'notes','qeydlər':'notes'}

def read_rows(f, name):
    f.seek(0)
    if name.lower().endswith('.csv'):
        text=f.read().decode('utf-8-sig')
        first=text.split('\n',1)[0]
        table=list(csv.reader(io.StringIO(text),delimiter=';' if first.count(';')>first.count(',') else ','))
    elif name.lower().endswith('.xlsx'):
        from openpyxl import load_workbook
        table=list(load_workbook(f,data_only=True,read_only=True).active.iter_rows(values_only=True))
    else: raise ValueError('Yalnız CSV və XLSX faylları qəbul edilir.')
    if not table: raise ValueError('Fayl boşdur.')
    keys=[COLUMNS.get(str(h or '').strip().replace('İ','i').lower()) for h in table[0]]
    if 'first_name' not in keys or 'last_name' not in keys: raise ValueError('Faylda "Ad" və "Soyad" (first_name, last_name) sütunları olmalıdır.')
    rows=[]
    for line,cells in enumerate(table[1:],start=2):
        row={}
        for key,value in zip(keys,cells):
            if not key or value is None: continue
            if isinstance(value,datetime): value=value.date()
            row[key]=value.isoformat() if isinstance(value,date) else str(value).strip()
        if any(row.values()): rows.append((line,row))
    return rows

def build_coaches(rows):
    ready,errors,seen=[],[],set()
    for line,row in rows:
        data={k:row.get(k,'') for k in NAMES}
        try:
            if not data['first_name'] or not data['last_name']: raise ValueError('Ad və soyad tələb olunur.')
            raw=data.pop('birth_date'); birth=None
            if raw:
                for pattern in ('%Y-%m-%d','%d.%m.%Y','%d/%m/%Y'):
                    try: birth=datetime.strptime(raw,pattern).date(); break
                    except ValueError: pass
                if not birth: raise ValueError('Doğum tarixi oxunmadı (məsələn: 25.03.1990).')
            coach=Coach(birth_date=birth,**data)
            coach.full_clean()
            fin=coach.fin_reference.lower()
            if fin and (fin in seen or fin_duplicate(fin)): raise ValueError('Bu FIN artıq var.')
            if fin: seen.add(fin)
            ready.append(coach)
        except ValidationError as e: errors.append({'row':line,'error':validation_text(e)})
        except ValueError as e: errors.append({'row':line,'error':str(e)})
    return ready,errors

@login_required
def import_page(request): return render(request,'registry/imports.html',{'batches':ImportBatch.objects.order_by('-created_at')[:30]})
@login_required
def import_template(request):
    return workbook_response('affa_numune.xlsx',[('Məşqçilər',['Ad','Soyad','Atasının adı','Doğum tarixi','FIN','Telefon','E-poçt','Region','Klub','Qeydlər'],[])])
@login_required
def import_upload(request):
    f=request.FILES.get('file') if request.method=='POST' else None
    if not f: return redirect('import_page')
    if f.size > 5*1024*1024 or not f.name.lower().endswith(('.csv','.xlsx')) or len(f.name)>200:
        messages.error(request,'Yalnız 5 MB-a qədər CSV və ya XLSX faylı qəbul edilir.'); return redirect('import_page')
    batch=ImportBatch.objects.create(file=f,original_name=f.name,uploaded_by=request.user)
    try:
        rows=read_rows(f,f.name); ready,errors=build_coaches(rows)
        batch.rows_total=len(rows); batch.rows_valid=len(ready); batch.errors=errors
    except Exception as e:
        batch.status='failed'; batch.errors=[{'error':str(e) if isinstance(e,ValueError) else 'Fayl oxunmadı.'}]
    batch.save()
    audit(request,'import_staged',batch,{'file':f.name,'rows':batch.rows_total,'valid':batch.rows_valid})
    messages.info(request,f'Fayl yoxlandı: {batch.rows_valid}/{batch.rows_total} uyğun sətir. Admin "Bazaya əlavə et" basandan sonra yazılacaq.')
    return redirect('import_page')
@admin_required
@require_POST
def import_commit(request,pk):
    with transaction.atomic():
        batch=get_object_or_404(ImportBatch.objects.select_for_update(),pk=pk,status='review')
        try:
            with batch.file.open('rb') as handle: ready,errors=build_coaches(read_rows(handle,batch.original_name))
        except Exception:
            messages.error(request,'Fayl oxunmadı. Onu silib yenidən yükləyin.'); return redirect('import_page')
        for coach in ready: coach.created_by=request.user; coach.save()
        batch.status='committed'; batch.rows_valid=len(ready); batch.errors=errors; batch.save()
        audit(request,'import_committed',batch,{'created':len(ready)})
    messages.success(request,f'{len(ready)} məşqçi bazaya əlavə edildi. Buraxılan sətir: {len(errors)}.'); return redirect('import_page')
@admin_required
@require_POST
def import_delete(request,pk):
    batch=get_object_or_404(ImportBatch,pk=pk); audit(request,'import_deleted',batch,{'file':batch.original_name})
    batch.file.delete(save=False); batch.delete()
    messages.success(request,'İdxal qeydi silindi. Bazaya yazılmış məşqçilər qalır.'); return redirect('import_page')

STATUS_TEXT={'active':'Aktiv','expiring':'Bitmək üzrədir','expired':'Bitib'}
@admin_required
def export_excel(request):
    qs,_=filtered_coaches(request)
    coaches=list(qs.prefetch_related('custom_values','licenses','jobs','trainings'))
    fields=list(CustomField.objects.filter(is_active=True).order_by('id'))
    main,licenses,jobs,trainings=[],[],[],[]
    for c in coaches:
        vals={v.field_id:v.value for v in c.custom_values.all()}; lic=c.current_license
        main.append([c.affa_id,c.first_name,c.last_name,c.father_name,c.birth_date,c.fin_reference,c.phone,c.email,c.region,c.club,lic.category if lic else '',lic.expiry_date if lic else None,STATUS_TEXT[lic.status] if lic else 'Yoxdur',c.notes]+[vals.get(f.id,'') for f in fields])
        who=[c.affa_id,c.full_name]
        licenses+=[who+[x.category,x.license_number,x.issue_date,x.expiry_date,STATUS_TEXT[x.status]] for x in c.licenses.all()]
        jobs+=[who+[x.club,x.position,x.start_date,x.end_date] for x in c.jobs.all()]
        trainings+=[who+[x.title,x.date,float(x.hours)] for x in c.trainings.all()]
    audit(request,'coach_export',request.user,{'count':len(coaches)})
    return workbook_response(f'affa_mesqciler_{timezone.localdate():%Y-%m-%d}.xlsx',[
        ('Məşqçilər',['AFFA ID','Ad','Soyad','Atasının adı','Doğum tarixi','FIN','Telefon','E-poçt','Region','Klub','Lisenziya','Bitmə tarixi','Status','Qeydlər']+[f.name for f in fields],main),
        ('Lisenziyalar',['AFFA ID','Məşqçi','Kateqoriya','Lisenziya №','Verilmə','Bitmə','Status'],licenses),
        ('İş yerləri',['AFFA ID','Məşqçi','Klub / Təşkilat','Vəzifə','Başlama','Bitmə'],jobs),
        ('Təlimlər',['AFFA ID','Məşqçi','Təlim','Tarix','Saat'],trainings)])

@admin_required
def custom_fields(request):
    if request.method=='POST':
        name=request.POST.get('name','').strip()
        if name and len(name)<=80:
            f,created=field_by_name(name,request.POST.get('field_type','text'))
            if created: audit(request,'custom_field_created',f); messages.success(request,'Sahə yaradıldı.')
            else: messages.info(request,'Bu adda sahə artıq var.')
        else: messages.error(request,'Sahə adı 1–80 simvol olmalıdır.')
        return redirect('custom_fields')
    return render(request,'registry/custom_fields.html',{'fields':CustomField.objects.all().order_by('name'),'types':CustomField.FIELD_TYPES})
@admin_required
@require_POST
def custom_field_update(request,pk):
    f=get_object_or_404(CustomField,pk=pk); action=request.POST.get('action')
    if action=='delete':
        with transaction.atomic():
            audit(request,'custom_field_deleted',f,{'name':f.name})
            CustomFieldValue.objects.filter(field=f).delete(); f.delete()
        messages.success(request,'Sahə silindi.')
    elif action=='toggle':
        f.is_active=not f.is_active; f.save(update_fields=['is_active']); audit(request,'custom_field_toggled',f)
    elif action=='rename':
        name=request.POST.get('name','').strip()
        if not name or len(name)>80 or CustomField.objects.filter(name__iexact=name).exclude(pk=f.pk).exists():
            messages.error(request,'Ad boşdur, çox uzundur və ya artıq istifadə olunur.')
        else: f.name=name; f.save(update_fields=['name']); audit(request,'custom_field_renamed',f); messages.success(request,'Sahənin adı dəyişdirildi.')
    return redirect('custom_fields')

@login_required
@require_POST
def document_upload(request,pk):
    coach=get_object_or_404(Coach,pk=pk,is_deleted=False)
    f=request.FILES.get('file'); title=request.POST.get('title','').strip()
    if not f or not title:
        messages.error(request,'Sənəd adı və fayl mütləqdir.'); return redirect('coach_detail',pk=pk)
    if f.size > 10*1024*1024:
        messages.error(request,'Fayl ölçüsü 10 MB-dan çox ola bilməz.'); return redirect('coach_detail',pk=pk)
    doc=CoachDocument(coach=coach,title=title,file=f,uploaded_by=request.user)
    try: doc.full_clean()
    except ValidationError:
        messages.error(request,'Fayl növü və ya adı qəbul edilmir.'); return redirect('coach_detail',pk=pk)
    doc.save()
    audit(request,'document_uploaded',doc,{'coach_id':coach.pk,'filename':f.name})
    messages.success(request,'Sənəd yükləndi.'); return redirect('coach_detail',pk=pk)

@login_required
def document_download(request,pk):
    d=get_object_or_404(CoachDocument,pk=pk)
    if not d.file or (d.coach.is_deleted and not request.user.is_staff): raise Http404
    try: handle=d.file.open('rb')
    except FileNotFoundError: raise Http404
    audit(request,'document_accessed',d)
    return FileResponse(handle,as_attachment=True,filename=os.path.basename(d.file.name))
@admin_required
@require_POST
def document_delete(request,pk):
    d=get_object_or_404(CoachDocument,pk=pk); coach_id=d.coach_id
    audit(request,'document_deleted',d,{'coach_id':coach_id,'title':d.title}); d.file.delete(save=False); d.delete()
    messages.success(request,'Sənəd silindi.'); return redirect('coach_detail',pk=coach_id)

def password_error(password, user):
    try: validate_password(password,user)
    except ValidationError as e: return ' '.join(e.messages)

@admin_required
def user_list(request):
    if request.method=='POST':
        username=request.POST.get('username','').strip(); password=request.POST.get('password','')
        admin=request.POST.get('role')=='admin'
        user=User(username=username,is_staff=admin,is_superuser=admin)
        user.set_password(password)
        try: user.full_clean()
        except ValidationError as e: messages.error(request,validation_text(e)); return redirect('user_list')
        error=password_error(password,user)
        if error: messages.error(request,error); return redirect('user_list')
        user.save(); audit(request,'user_created',user,{'admin':admin}); messages.success(request,f'{username} hesabı yaradıldı.')
        return redirect('user_list')
    return render(request,'registry/users.html',{'accounts':User.objects.order_by('-is_staff','username')})
@admin_required
@require_POST
def user_update(request,pk):
    user=get_object_or_404(User,pk=pk); action=request.POST.get('action')
    if user==request.user:
        messages.error(request,'Öz hesabınızı burada dəyişmək olmaz. Şifrə üçün "Şifrəm" bölməsinə keçin.'); return redirect('user_list')
    if action=='delete':
        audit(request,'user_deleted',user,{'username':user.username}); user.delete(); messages.success(request,'Hesab silindi.')
    elif action=='role':
        user.is_staff=not user.is_staff; user.is_superuser=user.is_staff; user.save(); audit(request,'user_role',user,{'admin':user.is_staff})
    elif action=='toggle':
        user.is_active=not user.is_active; user.save(); audit(request,'user_toggled',user,{'active':user.is_active})
    elif action=='password':
        password=request.POST.get('password',''); error=password_error(password,user)
        if error: messages.error(request,error)
        else: user.set_password(password); user.save(); audit(request,'user_password_reset',user); messages.success(request,f'{user.username} üçün şifrə dəyişdirildi.')
    return redirect('user_list')
@login_required
def account(request):
    error=None
    if request.method=='POST':
        new=request.POST.get('new','')
        if not request.user.check_password(request.POST.get('old','')): error='Hazırkı şifrə yanlışdır.'
        else: error=password_error(new,request.user)
        if not error:
            request.user.set_password(new); request.user.save(); update_session_auth_hash(request,request.user)
            audit(request,'password_changed',request.user); messages.success(request,'Şifrəniz dəyişdirildi.'); return redirect('dashboard')
    return render(request,'registry/account.html',{'error':error})

def csrf_failure(request, reason=''):
    # A page left open too long (or sent twice) carries an old token
    messages.error(request,'Səhifə köhnəlmişdi. Yenidən cəhd edin.',fail_silently=True)
    return redirect('dashboard' if getattr(request,'user',None) and request.user.is_authenticated else 'login')
