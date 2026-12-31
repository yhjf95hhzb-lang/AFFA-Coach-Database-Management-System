import csv, io, json, os
from decimal import Decimal, InvalidOperation
from datetime import date, datetime, timedelta
from functools import wraps
from django.contrib import messages
from django.core.mail import send_mail
from django.conf import settings
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.core.signing import BadSignature, Signer
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.csrf import csrf_exempt
from django.http import JsonResponse
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, FileResponse, Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST
from .excel import workbook_response
from .extract import TEXT_EXT, field_for, parse_text, plain, text_from
from .models import Coach, License, CoachDocument, CustomField, CustomFieldValue, AuditLog, ImportBatch, Employment, Training, LicenseCategory, LicenseField, StoredFile
from .security_notifications import send_security_email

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
    ip = request.META.get('REMOTE_ADDR')
    record = AuditLog.objects.create(actor=request.user if request.user.is_authenticated else None, action=action, object_type=obj.__class__.__name__, object_id=str(obj.pk), details=details or {}, ip_address=ip)
    try:
        stamp = timezone.localtime(record.created_at).strftime('%d.%m.%Y %H:%M:%S')
        actor = request.user.get_username() if request.user.is_authenticated else 'Naməlum istifadəçi'
        ua = request.META.get('HTTP_USER_AGENT', 'Məlumat yoxdur')[:350]
        body = (
            'CoachBase AZ təhlükəsizlik bildirişi\n\n'
            f'İstifadəçi: {actor}\nƏməliyyat: {action}\nObyekt: {obj.__class__.__name__} / {obj.pk}\n'
            f'IP ünvanı: {ip or "Məlum deyil"}\nTarix və saat (Bakı): {stamp}\n'
            f'Sorğu yolu: {request.path}\nBrauzer: {ua}\n'
            f'Əlavə məlumat: {json.dumps(details or {}, ensure_ascii=False, default=str)[:1500]}'
        )
        send_security_email(f'[CoachBase AZ] Təhlükəsizlik: {action}', body)
    except Exception:
        pass
    return record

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
    batch_id=request.POST.get('batch') or request.GET.get('batch','')
    batch=ImportBatch.objects.filter(pk=batch_id,status='review').first() if batch_id.isdigit() and not coach else None
    def page(form, values, new_fields=(), error=None, report=None):
        rows=[{'id':f.id,'name':f.name,'type':{'phone':'tel'}.get(f.field_type,f.field_type),'value':values.get(f.id,'')} for f in fields]
        return render(request,'registry/coach_form.html',{'coach':coach,'form':form,'fields':rows,'new_fields':new_fields,'types':CustomField.FIELD_TYPES,'error':error,'report':report,'batch':batch})
    saved_values={x.field_id:x.value for x in coach.custom_values.all()} if coach else {}
    saved_form={k:getattr(coach,k) for k in NAMES} if coach else {}
    if coach and coach.birth_date: saved_form['birth_date']=coach.birth_date.isoformat()
    def merge(found, unused):
        form,values,filled=dict(saved_form),dict(saved_values),[]
        by_name={f'custom:{f.name}':f.id for f in fields}
        for key,value in found.items():
            if key in NAMES and not form.get(key): form[key]=value; filled.append(f'{LABELS[key]}: {value}')
            elif key in by_name and not values.get(by_name[key]): values[by_name[key]]=value; filled.append(f'{key[7:]}: {value}')
        missing=[LABELS[k] for k in NAMES if k!='notes' and not form.get(k)]
        return page(form,values,report={'filled':filled,'missing':missing,'unused':unused[:25]})
    if request.method=='POST' and request.POST.get('action')=='autofill':
        found,unused,problems=read_sources(request,[f.name for f in fields])
        for problem in problems: messages.error(request,problem)
        return merge(found,unused)
    if request.method=='GET' and batch:
        try:
            with batch.file.open('rb') as handle: rows,unknown=read_rows(handle,batch.original_name,[f.name for f in fields])
            return merge(rows[0][1],unknown)
        except Exception: messages.error(request,'Qeyd oxunmadı.')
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
        if batch: batch.status='committed'; batch.save(update_fields=['status'])
        messages.success(request,'Məşqçi məlumatları yadda saxlanıldı.')
        return redirect('coach_detail',pk=c.pk)
    return page(saved_form,saved_values)

def read_sources(request, extra_names):
    """Reads every chosen file and the pasted text; earlier sources win."""
    found,unused,problems={},[],[]
    texts=[]
    for upload in request.FILES.getlist('source')[:10]:
        try: texts.append(text_from(upload))
        except ValueError as error: problems.append(f'{upload.name}: {error}')
    pasted=request.POST.get('text','').strip()
    if pasted: texts.append(pasted[:20000])
    if not texts and not problems: problems.append('Əvvəlcə fayl seçin və ya mətn yapışdırın.')
    for text in texts:
        values,rest=parse_text(text,extra_names)
        for key,value in values.items(): found.setdefault(key,value)
        unused+=rest
    return found,unused,problems

def current_licenses():
    latest={}
    for x in License.objects.filter(coach__is_deleted=False).select_related('coach'): latest.setdefault(x.coach_id,x)
    return list(latest.values())

@login_required
def dashboard(request):
    coaches=Coach.objects.filter(is_deleted=False); licenses=current_licenses(); today=timezone.localdate()
    if not request.user.is_staff:
        coaches=coaches.filter(created_by=request.user)
        licenses=[x for x in licenses if x.coach.created_by_id==request.user.id]
    stats={'coaches':coaches.count(),'active':sum(x.status!='expired' for x in licenses),'expired':sum(x.status=='expired' for x in licenses),'none':coaches.filter(licenses__isnull=True).count()}
    attention=sorted((x for x in licenses if x.expiry_date<=today+timedelta(days=90)),key=lambda x:x.expiry_date)
    stats['soon']=sum(x.expiry_date>=today for x in attention)
    category_counts={}
    for item in licenses:
        category_counts[item.category]=category_counts.get(item.category,0)+1
    category_items=sorted(category_counts.items(),key=lambda pair:(pair[0] not in ('UEFA Pro','UEFA A','UEFA B','UEFA C'),pair[0].casefold()))
    return render(request,'registry/dashboard.html',{'stats':stats,'attention':attention[:20],'recent':coaches.order_by('-created_at')[:5],'category_items':category_items,'temporary_db':not settings.DEBUG and settings.DATABASES['default']['ENGINE'].endswith('sqlite3')})

STATUSES=[('valid','Etibarlı'),('soon','90 günə bitir'),('active','Aktiv'),('expiring','30 günə bitir'),('expired','Bitib'),('none','Lisenziyasız')]

def filtered_coaches(request):
    archived=request.user.is_staff and request.GET.get('archived')=='1'
    get=lambda k: request.GET.get(k,'').strip()
    qs=Coach.objects.filter(is_deleted=archived)
    if not request.user.is_staff: qs=qs.filter(created_by=request.user)
    for word in get('q').split():
        qs=qs.filter(Q(affa_id__icontains=word)|Q(first_name__icontains=word)|Q(last_name__icontains=word)|Q(father_name__icontains=word)|Q(fin_reference__icontains=word)|Q(phone__icontains=word)|Q(club__icontains=word)|Q(custom_values__value__icontains=word))
    if get('region'): qs=qs.filter(region__icontains=get('region'))
    status,category=get('status'),get('category')
    if status or category:
        latest={}
        for x in License.objects.all(): latest.setdefault(x.coach_id,x)
        if status=='none': qs=qs.exclude(pk__in=latest)
        elif status in ('active','expiring','expired'): qs=qs.filter(pk__in=[k for k,x in latest.items() if x.status==status])
        elif status=='valid': qs=qs.filter(pk__in=[k for k,x in latest.items() if x.status!='expired'])
        elif status=='soon':
            today=timezone.localdate()
            qs=qs.filter(pk__in=[k for k,x in latest.items() if today<=x.expiry_date<=today+timedelta(days=90)])
        if category: qs=qs.filter(pk__in=[k for k,x in latest.items() if x.category==category])
    return qs.distinct().order_by('last_name','first_name','id'), archived

@login_required
def coach_list(request):
    qs,archived=filtered_coaches(request)
    page=Paginator(qs.prefetch_related('licenses'),50).get_page(request.GET.get('page'))
    params=request.GET.copy(); params.pop('page',None)
    categories=sorted(set(License.objects.values_list('category',flat=True)))
    return render(request,'registry/coach_list.html',{'coaches':page,'page':page,'params':params.urlencode(),'q':request.GET.get('q','').strip(),'region':request.GET.get('region','').strip(),'status':request.GET.get('status',''),'category':request.GET.get('category',''),'statuses':STATUSES,'categories':categories,'archived':archived,'total':page.paginator.count})

@admin_required
def coach_create(request): return coach_form(request)
@admin_required
def coach_edit(request,pk): return coach_form(request,get_object_or_404(Coach,pk=pk,is_deleted=False))

ACTIONS={'coach_saved':'Məlumat yadda saxlanıldı','coach_soft_deleted':'Arxivə köçürüldü','coach_restored':'Bərpa edildi','license_issued':'Lisenziya əlavə edildi','license_updated':'Lisenziya dəyişdirildi','license_deleted':'Lisenziya silindi','document_uploaded':'Sənəd yükləndi','document_deleted':'Sənəd silindi','job_added':'İş yeri əlavə edildi','job_deleted':'İş yeri silindi','training_added':'Təlim əlavə edildi','training_deleted':'Təlim silindi'}

@login_required
def coach_detail(request,pk):
    coach=get_object_or_404(Coach,pk=pk,is_deleted=False)
    if not request.user.is_staff and coach.created_by_id!=request.user.id:
        return render(request,'registry/welcome.html')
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
    if not request.user.is_staff and coach.created_by_id!=request.user.id: raise Http404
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

@admin_required
@require_POST
def job_add(request,pk): return add_record(request,pk,Employment,('club','position','start_date','end_date'),'job_added')
@admin_required
@require_POST
def job_delete(request,pk): return delete_record(request,pk,Employment,'job_deleted')
@admin_required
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
def coach_delete_permanent(request,pk):
    c=get_object_or_404(Coach,pk=pk,is_deleted=False)
    with transaction.atomic():
        audit(request,'coach_deleted',c,{'affa_id':c.affa_id,'name':c.full_name,'permanent':True})
        for d in c.documents.all(): d.file.delete(save=False)
        if c.photo: c.photo.delete(save=False)
        c.licenses.all().delete()
        c.delete()
    messages.success(request,'Məşqçi və ona bağlı qeydlər həmişəlik silindi.')
    return redirect('coach_list')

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
    status=request.GET.get('status','')
    category=request.GET.get('category','').strip()
    all_licenses=License.objects.filter(coach__is_deleted=False).select_related('coach')
    if not request.user.is_staff: all_licenses=all_licenses.filter(coach__created_by=request.user)
    category_counts={}
    for item in current_licenses():
        if not request.user.is_staff and item.coach.created_by_id!=request.user.id: continue
        category_counts[item.category]=category_counts.get(item.category,0)+1
    categories=sorted(category_counts, key=lambda value: (value not in ('UEFA Pro','UEFA A','UEFA B','UEFA C'), value.casefold()))
    if status in ('active','expiring','expired'):
        licenses=[x for x in current_licenses() if x.status==status and (request.user.is_staff or x.coach.created_by_id==request.user.id)]
    else:
        licenses=all_licenses
    if category:
        licenses=[x for x in licenses if x.category==category]
    return render(request,'registry/license_list.html',{'extra_fields':LicenseField.objects.all(),'licenses':licenses,'status':status,'category':category,'categories':categories,'category_counts':category_counts,'category_items':[(name,category_counts[name]) for name in categories]})

def license_form(request, lic=None):
    coaches=Coach.objects.filter(is_deleted=False).order_by('last_name','first_name')
    if request.method=='POST':
        form={k:request.POST.get(k,'').strip() for k in ('coach','category','license_number','issue_date')}
        form['category']=request.POST.get('category_other','').strip() or form['category']
    elif lic: form={'coach':str(lic.coach_id),'category':lic.category,'license_number':lic.license_number,'issue_date':lic.issue_date.isoformat()}
    else: form={'coach':request.GET.get('coach','')}
    def page(error=None):
        options=['UEFA Pro','UEFA A','UEFA B','UEFA C']
        for x in list(LicenseCategory.objects.values_list('name',flat=True))+list(License.objects.values_list('category',flat=True))+[form.get('category')]:
            if x and x not in options: options.append(x)
        posted=request.method=='POST'
        saved=lic.extra if lic else {}
        rows=[{'id':f.id,'name':f.name,'value':request.POST.get(f'extra_{f.id}','') if posted else saved.get(f.name,'')} for f in LicenseField.objects.all()]
        return render(request,'registry/license_form.html',{'extra_rows':rows,'coaches':coaches,'form':form,'license':lic,'error':error,'options':options})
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
    extra=dict(item.extra or {})
    for f in LicenseField.objects.all():
        if f'extra_{f.id}' in request.POST: extra[f.name]=request.POST[f'extra_{f.id}'].strip()[:500]
    new_name=request.POST.get('new_extra_name','').strip()[:80]
    if new_name:
        field,_=LicenseField.objects.get_or_create(name=new_name)
        extra[field.name]=request.POST.get('new_extra_value','').strip()[:500]
    item.extra={k:v for k,v in extra.items() if v}
    item.save()
    if item.category: LicenseCategory.objects.get_or_create(name=item.category)
    audit(request,'license_updated' if lic else 'license_issued',item,{'expiry_date':item.expiry_date.isoformat()})
    messages.success(request,f'Lisenziya yadda saxlanıldı. Bitmə tarixi: {item.expiry_date:%d.%m.%Y}.'); return redirect('coach_detail',pk=coach.pk)
@admin_required
def license_create(request): return license_form(request)
@admin_required
def license_edit(request,pk): return license_form(request,get_object_or_404(License,pk=pk,coach__is_deleted=False))
@admin_required
@require_POST
def license_delete(request,pk):
    lic=get_object_or_404(License,pk=pk); coach_id=lic.coach_id
    audit(request,'license_deleted',lic,{'coach_id':coach_id,'category':lic.category}); lic.delete()
    messages.success(request,'Lisenziya silindi.'); return redirect('coach_detail',pk=coach_id)

IGNORED={'timestamp','zaman damgasi','vaxt damgasi','отметка времени'}

def read_rows(f, name, extra_names=()):
    """Returns (rows, titles of the columns that are not used)."""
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
    if len(table)>5001: raise ValueError('Bir faylda ən çox 5000 sətir ola bilər.')
    extra={plain(n):n for n in extra_names}
    keys,unknown=[],[]
    for title in table[0]:
        key=field_for(str(title or ''),extra)
        if key and key.startswith('custom:'): key='custom:'+extra[key[7:]]
        keys.append(key)
        if not key and str(title or '').strip() and plain(title) not in IGNORED: unknown.append(str(title).strip())
    rows=[]
    for line,cells in enumerate(table[1:],start=2):
        row={}
        for key,value in zip(keys,cells):
            if not key or value is None: continue
            if isinstance(value,datetime): value=value.date()
            value=value.isoformat() if isinstance(value,date) else str(value).strip()
            if value: row.setdefault(key,value)
        full=row.pop('full_name','').split()
        if len(full)>=2:  # Soyad Ad Ata
            row.setdefault('last_name',full[0]); row.setdefault('first_name',full[1])
            if len(full)>2: row.setdefault('father_name',' '.join(full[2:]))
        if row: rows.append((line,row))
    return rows,unknown

def set_value(coach, key, value):
    """Puts one value on the coach if it is valid for that field."""
    if key=='birth_date':
        parsed=None
        for pattern in ('%Y-%m-%d','%d.%m.%Y','%d/%m/%Y'):
            try: parsed=datetime.strptime(value,pattern).date(); break
            except ValueError: pass
        if not parsed or not date(1900,1,1)<=parsed<=timezone.localdate(): return False
        coach.birth_date=parsed; return True
    try: setattr(coach,key,Coach._meta.get_field(key).clean(value,coach))
    except ValidationError: return False
    return True

def build_coaches(rows):
    ready,errors,seen=[],[],set()
    types={f.name:f for f in CustomField.objects.filter(is_active=True)}
    for line,row in rows:
        coach,extras,skipped=Coach(),[],[]
        for key,value in row.items():
            if key.startswith('custom:'):
                field=types.get(key[7:])
                if field and check_value(field.field_type,value): extras.append((field,value))
                else: skipped.append(key[7:])
            elif not set_value(coach,key,value): skipped.append(LABELS[key])
        fin=coach.fin_reference.lower()
        if not coach.first_name or not coach.last_name: errors.append({'row':line,'error':'Sətir əlavə olunmadı: ad və soyad tələb olunur.'}); continue
        if fin and (fin in seen or fin_duplicate(fin)): errors.append({'row':line,'error':f'Sətir əlavə olunmadı: FIN {coach.fin_reference} artıq var.'}); continue
        if fin: seen.add(fin)
        if skipped: errors.append({'row':line,'error':'Səhv olduğu üçün əlavə olunmadı: '+', '.join(skipped)+' (qalan xanalar yazılacaq).'})
        ready.append((coach,extras))
    return ready,errors

def table_file(name, record):
    """A one-record table, so documents and forms go through the same review."""
    clean=lambda t: ' '.join(str(t).replace(';',' ').replace(',',' ').split())
    out=io.StringIO(); writer=csv.writer(out,delimiter=';')
    writer.writerow([clean(k[7:] if k.startswith('custom:') else LABELS.get(k,k)) for k in record])
    writer.writerow(list(record.values()))
    return ContentFile(out.getvalue().encode('utf-8-sig'),name=name)

def stage(request, upload, original_name, notes=()):
    """Stores a table and records what would be added from it."""
    batch=ImportBatch(original_name=original_name[-250:],uploaded_by=request.user if request.user.is_authenticated else None)
    batch.file.save(upload.name[-80:],upload,save=False)
    try:
        names=list(CustomField.objects.filter(is_active=True).values_list('name',flat=True))
        rows,unknown=read_rows(upload,original_name,names); ready,errors=build_coaches(rows)
        if unknown: errors.insert(0,{'error':'Bu sütunlar əlavə olunmadı: '+', '.join(unknown[:30])})
        batch.rows_total=len(rows); batch.rows_valid=len(ready); batch.errors=list(notes)+errors
    except Exception as e:
        batch.status='failed'; batch.errors=[{'error':str(e) if isinstance(e,ValueError) else 'Fayl oxunmadı.'}]
    batch.save()
    audit(request,'import_staged',batch,{'file':original_name,'rows':batch.rows_total,'valid':batch.rows_valid})
    return batch

@admin_required
def import_page(request):
    batches=list(ImportBatch.objects.order_by('-created_at')[:30])
    names=list(CustomField.objects.filter(is_active=True).values_list('name',flat=True))
    for b in batches:
        b.preview=[]
        if b.status!='review': continue
        try:
            with b.file.open('rb') as handle: rows,_=read_rows(handle,b.original_name,names)
            b.preview=[', '.join(f'{LABELS.get(k,k.removeprefix("custom:"))}: {v}' for k,v in row.items()) for _,row in rows[:3]]
        except Exception: pass
    return render(request,'registry/imports.html',{'batches':batches})
@login_required
def import_template(request):
    return workbook_response('affa_numune.xlsx',[('Məşqçilər',['Ad','Soyad','Atasının adı','Doğum tarixi','FIN','Telefon','E-poçt','Region','Klub','Qeydlər'],[])])
@admin_required
def import_upload(request):
    if request.method!='POST': return redirect('import_page')
    uploads=request.FILES.getlist('file')[:10]; pasted=request.POST.get('text','').strip()
    if not uploads and not pasted:
        messages.error(request,'Fayl seçin və ya mətn yapışdırın.'); return redirect('import_page')
    names=list(CustomField.objects.filter(is_active=True).values_list('name',flat=True))
    def from_text(text, label):
        found,unused=parse_text(text,names)
        if not found: raise ValueError('Uyğun məlumat tapılmadı.')
        notes=[{'error':'Bu sətirlər əlavə olunmadı: '+' | '.join(unused[:15])[:600]}] if unused else []
        return stage(request,table_file('oxunan.csv',found),f'{label} (oxunan).csv',notes)
    done=[]
    for upload in uploads:
        try:
            if upload.size>10*1024*1024: raise ValueError('Fayl 10 MB-dan böyükdür.')
            lower=upload.name.lower()
            if lower.endswith(('.csv','.xlsx')): done.append(stage(request,upload,upload.name))
            elif lower.endswith(TEXT_EXT): done.append(from_text(text_from(upload),upload.name))
            else: raise ValueError('Bu fayl növü qəbul edilmir.')
        except ValueError as e: messages.error(request,f'{upload.name}: {e}')
    if pasted:
        try: done.append(from_text(pasted[:20000],'Yapışdırılan mətn'))
        except ValueError as e: messages.error(request,f'Yapışdırılan mətn: {e}')
    for batch in done: messages.info(request,f'{batch.original_name}: {batch.rows_valid}/{batch.rows_total} qeyd hazırdır. Aşağıda yoxlayın.')
    return redirect('import_page')
@admin_required
@require_POST
def import_commit(request,pk):
    with transaction.atomic():
        batch=get_object_or_404(ImportBatch.objects.select_for_update(),pk=pk,status='review')
        try:
            names=list(CustomField.objects.filter(is_active=True).values_list('name',flat=True))
            with batch.file.open('rb') as handle: rows,unknown=read_rows(handle,batch.original_name,names)
            ready,errors=build_coaches(rows)
        except Exception:
            messages.error(request,'Fayl oxunmadı. Onu silib yenidən yükləyin.'); return redirect('import_page')
        for coach,extras in ready:
            coach.created_by=request.user; coach.save()
            for field,value in extras: CustomFieldValue.objects.create(coach=coach,field=field,value=value)
        kept=[e for e in batch.errors if 'row' not in e]
        batch.status='committed'; batch.rows_valid=len(ready); batch.errors=kept+errors; batch.save()
        audit(request,'import_committed',batch,{'created':len(ready)})
    messages.success(request,f'{len(ready)} məşqçi bazaya əlavə edildi.')
    for e in errors[:10]: messages.error(request,f"Sətir {e['row']}: {e['error']}")
    return redirect('import_page')

def form_token():
    return salted_hmac('affa.google-forms','v1').hexdigest()

@csrf_exempt
@require_POST
def form_receive(request):
    """Google Forms sends each answer here; it waits for review like an imported file."""
    try:
        if len(request.body)>100_000: raise ValueError
        data=json.loads(request.body)
        if not constant_time_compare(str(data.get('token','')),form_token()): return JsonResponse({'ok':False},status=403)
        answers={' '.join(str(k).replace(';',' ').replace(',',' ').split()):str(v).strip()[:2000] for k,v in data['answers'].items() if str(v).strip()}
        if not answers or len(answers)>60: raise ValueError
    except (ValueError, KeyError, AttributeError, TypeError):
        return JsonResponse({'ok':False},status=400)
    if ImportBatch.objects.filter(status='review',original_name__startswith='Google Forms').count()>=500:
        return JsonResponse({'ok':False},status=429)
    out=io.StringIO(); writer=csv.writer(out,delimiter=';'); writer.writerow(answers.keys()); writer.writerow(answers.values())
    content=ContentFile(out.getvalue().encode('utf-8-sig'),name='forms.csv')
    stage(request,content,f'Google Forms {timezone.localtime():%d.%m %H.%M}.csv')
    return JsonResponse({'ok':True})

@admin_required
def integrations(request):
    return render(request,'registry/integrations.html',{'token':form_token(),'endpoint':request.build_absolute_uri('/api/forms/')})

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
        if request.POST.get('kind')=='license_field_delete':
            item=get_object_or_404(LicenseField,pk=request.POST.get('id'))
            audit(request,'license_field_deleted',item,{'name':item.name}); item.delete()
            messages.success(request,'Sütun cədvəldən götürüldü.'); return redirect('license_list')
        if request.POST.get('kind')=='license_field':
            if name and len(name)<=80:
                item,created=LicenseField.objects.get_or_create(name=name)
                if created: audit(request,'license_field_created',item)
                messages.success(request,'Lisenziya xanası hazırdır. Cədvələ sütun kimi əlavə olundu.')
            else: messages.error(request,'Xana adı 1–80 simvol olmalıdır.')
            return redirect('license_list')
        elif request.POST.get('kind')=='license_category':
            if name and len(name)<=40:
                item,created=LicenseCategory.objects.get_or_create(name=name)
                if created: audit(request,'license_category_created',item); messages.success(request,'Lisenziya kateqoriyası əlavə edildi.')
                else: messages.info(request,'Bu kateqoriya artıq mövcuddur.')
            else: messages.error(request,'Kateqoriya adı 1–40 simvol olmalıdır.')
        elif name and len(name)<=80:
            f,created=field_by_name(name,request.POST.get('field_type','text'))
            if created: audit(request,'custom_field_created',f); messages.success(request,'Xüsusi sahə yaradıldı.')
            else: messages.info(request,'Bu adda sahə artıq var.')
        else: messages.error(request,'Sahə adı 1–80 simvol olmalıdır.')
        return redirect('custom_fields')
    categories=sorted(set(LicenseCategory.objects.values_list('name',flat=True))|set(License.objects.values_list('category',flat=True)))
    return render(request,'registry/custom_fields.html',{'fields':CustomField.objects.all().order_by('name'),'types':CustomField.FIELD_TYPES,'categories':categories})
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

@admin_required
@require_POST
def document_upload(request,pk):
    coach=get_object_or_404(Coach,pk=pk,is_deleted=False)
    files=request.FILES.getlist('file')[:10]; title=request.POST.get('title','').strip()
    if not files:
        messages.error(request,'Fayl seçin.'); return redirect('coach_detail',pk=pk)
    saved,filled=0,[]
    for number,f in enumerate(files,start=1):
        if f.size > 10*1024*1024:
            messages.error(request,f'{f.name}: 10 MB-dan böyükdür, əlavə olunmadı.'); continue
        name=(f'{title} {number}' if len(files)>1 else title) if title else f.name
        doc=CoachDocument(coach=coach,title=name[:180],file=f,uploaded_by=request.user)
        try: doc.full_clean()
        except ValidationError:
            messages.error(request,f'{f.name}: bu fayl növü qəbul edilmir, əlavə olunmadı.'); continue
        doc.save(); saved+=1
        audit(request,'document_uploaded',doc,{'coach_id':coach.pk,'filename':f.name})
        if request.POST.get('fill') and f.name.lower().endswith(TEXT_EXT):
            try: found,_=parse_text(text_from(f))
            except ValueError as e: messages.error(request,f'{f.name}: {e}'); continue
            for key,value in found.items():
                if key not in NAMES or getattr(coach,key): continue
                if key=='fin_reference' and fin_duplicate(value,coach.pk): continue
                if set_value(coach,key,value): filled.append(f'{LABELS[key]}: {value}')
    if filled:
        coach.save(); audit(request,'coach_saved',coach,{'affa_id':coach.affa_id})
        messages.success(request,'Sənəddən dolduruldu (yoxlayın): '+'; '.join(filled))
    elif saved and request.POST.get('fill'): messages.info(request,'Sənəddən boş xanalara yazılacaq yeni məlumat tapılmadı.')
    if saved: messages.success(request,f'{saved} sənəd yükləndi.')
    return redirect('coach_detail',pk=pk)

@login_required
def document_download(request,pk):
    d=get_object_or_404(CoachDocument,pk=pk)
    if not request.user.is_staff and d.coach.created_by_id!=request.user.id: raise Http404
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


@admin_required
def appearance_settings(request):
    defaults = {'page_bg':'#f1f7f2','sidebar_bg':'#e8f3eb','accent':'#4f9465','text':'#23483b','card_bg':'#ffffff'}
    stored = StoredFile.objects.filter(name='coachbase_ui_theme.json').first()
    try:
        theme = {**defaults, **(json.loads(bytes(stored.content).decode('utf-8')) if stored else {})}
    except Exception:
        theme = defaults.copy()
    if request.method == 'POST':
        candidate = {key: request.POST.get(key, defaults[key]).strip() for key in defaults}
        valid = all(len(value)==7 and value.startswith('#') and all(c in '0123456789abcdefABCDEF' for c in value[1:]) for value in candidate.values())
        if not valid:
            messages.error(request, 'Rəng kodu düzgün deyil. HEX formatından istifadə edin.')
        else:
            StoredFile.objects.update_or_create(name='coachbase_ui_theme.json', defaults={'content':json.dumps(candidate).encode('utf-8')})
            audit(request, 'appearance_theme_updated', request.user, {'theme':candidate})
            messages.success(request, 'Rənglər yadda saxlanıldı və bütün istifadəçilərə tətbiq olundu.')
            return redirect('appearance_settings')
    return render(request, 'registry/appearance_settings.html', {'theme':theme})

@admin_required
def backup_excel_download(request):
    """Download a readable Excel snapshot of registry data (not a restorable binary backup)."""
    coaches=list(Coach.objects.filter(is_deleted=False).select_related('created_by').prefetch_related('licenses','jobs','trainings','documents','custom_values'))
    fields=list(CustomField.objects.filter(is_active=True).order_by('id'))
    coach_rows=[]; license_rows=[]; job_rows=[]; training_rows=[]; document_rows=[]
    for c in coaches:
        values={v.field_id:v.value for v in c.custom_values.all()}
        lic=c.current_license
        coach_rows.append([c.affa_id,c.first_name,c.last_name,c.father_name,c.birth_date,c.phone,c.email,c.region,c.club,lic.category if lic else '',lic.issue_date if lic else None,lic.expiry_date if lic else None,lic.status if lic else 'Yoxdur']+[values.get(f.id,'') for f in fields])
        who=[c.affa_id,c.full_name]
        license_rows.extend([who+[x.category,x.license_number,x.issue_date,x.expiry_date,x.status] for x in c.licenses.all()])
        job_rows.extend([who+[x.club,x.position,x.start_date,x.end_date] for x in c.jobs.all()])
        training_rows.extend([who+[x.title,x.date,float(x.hours)] for x in c.trainings.all()])
        document_rows.extend([who+[d.title,os.path.basename(d.file.name),d.uploaded_at,d.uploaded_by.username if d.uploaded_by else ''] for d in c.documents.all()])
    accounts=[[x.username,'Admin' if x.is_staff else 'İstifadəçi','Aktiv' if x.is_active else 'Deaktiv'] for x in User.objects.order_by('username')]
    audit(request,'coach_export',request.user,{'count':len(coaches),'format':'xlsx_backup'})
    return workbook_response(f'coachbase_az_ehtiyat_{timezone.localdate():%Y-%m-%d}.xlsx',[
      ('Məşqçilər',['Coach ID','Ad','Soyad','Ata adı','Doğum tarixi','Telefon','E-poçt','Region','Klub','Cari lisenziya','Verilmə','Bitmə','Status']+[f.name for f in fields],coach_rows),
      ('Lisenziyalar',['Coach ID','Məşqçi','Kateqoriya','Lisenziya №','Verilmə','Bitmə','Status'],license_rows),
      ('İş yerləri',['Coach ID','Məşqçi','Klub','Vəzifə','Başlama','Bitmə'],job_rows),
      ('Təlimlər',['Coach ID','Məşqçi','Təlim','Tarix','Saat'],training_rows),
      ('Sənədlər siyahısı',['Coach ID','Məşqçi','Sənəd','Fayl adı','Yüklənmə tarixi','Yükləyən'],document_rows),
      ('Hesablar',['İstifadəçi','Rol','Status'],accounts)])



@csrf_exempt
@require_POST
def run_notices(request):
    """Called once a day by an outside scheduler."""
    from .notify import run
    token = os.getenv('CRON_TOKEN', '')
    if not token or not constant_time_compare(request.headers.get('X-Cron-Token', ''), token):
        return JsonResponse({'ok': False}, status=403)
    result = run(current_licenses())
    failed = any(str(x).startswith('error') for x in result.values())
    return JsonResponse({'ok': not failed, **result}, status=502 if failed else 200)


@login_required
def about(request):
    return render(request, 'registry/about.html', {'app_version': '1.0.0', 'release_date': '30.12.2026'})

@login_required
def feedback(request):
    if request.method == 'POST':
        kind = request.POST.get('kind', 'suggestion')
        subject = request.POST.get('subject', '').strip()
        body = request.POST.get('body', '').strip()
        if kind not in ('suggestion', 'complaint') or not subject or not body or len(subject) > 160 or len(body) > 5000:
            messages.error(request, 'Mövzu və mətn daxil edin. Mətn 5000 simvoldan çox olmamalıdır.')
        else:
            AuditLog.objects.create(actor=request.user, action='user_feedback', object_type='Feedback', object_id=str(request.user.pk), details={'kind': kind, 'subject': subject, 'body': body}, ip_address=request.META.get('REMOTE_ADDR'))
            messages.success(request, 'Rəyiniz qeydə alındı. Təşəkkür edirik.')
            return redirect('feedback')
    return render(request, 'registry/feedback.html')

def robots_txt(request):
    # The registry is an authenticated private application; keep search crawlers out.
    return HttpResponse('User-agent: *\\nDisallow: /\\n', content_type='text/plain')

def sitemap_xml(request):
    # Do not expose authenticated registry routes in a public sitemap.
    return HttpResponse('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>', content_type='application/xml')

def public_home(request):
    if request.user.is_authenticated:
        return coach_list(request)
    return render(request, 'registry/welcome.html')

def robots_txt(request):
    body = 'User-agent: *\\nAllow: /\\nDisallow: /coaches/\\nDisallow: /licenses/\\nDisallow: /imports/\\nDisallow: /users/\\nDisallow: /account/\\nDisallow: /admin/\\nSitemap: ' + request.build_absolute_uri('/sitemap.xml') + '\\n'
    return HttpResponse(body, content_type='text/plain')

def sitemap_xml(request):
    from xml.sax.saxutils import escape
    location = escape(request.build_absolute_uri('/'))
    body = '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>' + location + '</loc></url></urlset>'
    return HttpResponse(body, content_type='application/xml')

@login_required
def assistant(request):
    if request.method == 'POST':
        question = request.POST.get('question', '').strip()
        api_key = os.getenv('OPENAI_API_KEY', '')
        if not question or len(question) > 2000:
            messages.error(request, 'Sualı daxil edin (ən çox 2000 simvol).')
        elif not api_key:
            messages.info(request, 'AI köməkçisi hazırdır, lakin aktivləşməsi üçün Render mühit dəyişənlərinə OPENAI_API_KEY əlavə edilməlidir. API açarını çatda paylaşmayın.')
        else:
            import urllib.request
            payload = {
                'model': os.getenv('OPENAI_MODEL', 'gpt-4.1-mini'),
                'input': [
                    {'role': 'system', 'content': 'Sən CoachBase AZ platformasının Azərbaycan dilində köməkçisisən. İstifadəçiyə sistemin istifadəsini izah et. Şəxsi məşqçi məlumatlarına, FIN, telefon, e-poçt, sənədlərə və verilənlər bazasına çıxışın yoxdur; belə məlumatları istəmə və uydurma. Hüquqi və tibbi qərarlar vermə. Cavabları qısa, aydın və Azərbaycan dilində yaz.'},
                    {'role': 'user', 'content': question}
                ],
                'max_output_tokens': 500
            }
            req = urllib.request.Request('https://api.openai.com/v1/responses', data=json.dumps(payload).encode('utf-8'), headers={'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'}, method='POST')
            try:
                with urllib.request.urlopen(req, timeout=30) as response:
                    result = json.loads(response.read().decode('utf-8'))
                answer = result.get('output_text', '') or 'Cavab alına bilmədi. Bir az sonra yenidən yoxlayın.'
                return render(request, 'registry/assistant.html', {'question': question, 'answer': answer, 'ai_ready': True})
            except Exception:
                messages.error(request, 'AI xidmətinə qoşulmaq mümkün olmadı. API açarını və Render loglarını yoxlayın.')
    return render(request, 'registry/assistant.html', {'ai_ready': bool(os.getenv('OPENAI_API_KEY'))})


CERT_SALT = 'license-certificate'

@login_required
def certificate(request, pk):
    lic = get_object_or_404(License.objects.select_related('coach'), pk=pk, coach__is_deleted=False)
    if not request.user.is_staff and lic.coach.created_by_id != request.user.id:
        raise Http404
    import segno
    url = request.build_absolute_uri(f'/verify/{Signer(salt=CERT_SALT).sign(lic.pk)}/')
    qr = segno.make(url, error='m').svg_data_uri(scale=4, border=2)
    return render(request, 'registry/certificate.html', {'l': lic, 'qr': qr, 'url': url})

def verify_license(request, token):
    """Public page behind the QR code: no FIN, phone or other private data."""
    try:
        pk = Signer(salt=CERT_SALT).unsign(token)
    except BadSignature:
        lic = None
    else:
        lic = License.objects.select_related('coach').filter(pk=pk, coach__is_deleted=False).first()
    response = render(request, 'registry/verify.html', {'l': lic})
    response['X-Robots-Tag'] = 'noindex'
    return response
