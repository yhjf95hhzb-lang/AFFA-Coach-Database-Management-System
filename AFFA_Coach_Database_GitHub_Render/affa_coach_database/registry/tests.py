import io
import json
import zipfile
from datetime import date
from PIL import Image, ImageDraw, ImageFont
from openpyxl import load_workbook
from django.test import TestCase, Client
from .extract import parse_text
from .views import form_token
from django.contrib.auth.models import User
from .models import Coach, License, Employment, Training
class CoachLicenseTests(TestCase):
    def test_affa_id_is_generated_and_unique(self):
        a=Coach.objects.create(first_name='A',last_name='B')
        b=Coach.objects.create(first_name='C',last_name='D')
        self.assertTrue(a.affa_id.startswith('AFFA-')); self.assertNotEqual(a.affa_id,b.affa_id)
    def test_license_expiry_three_calendar_years(self):
        u=User.objects.create_user('admin',password='StrongPass123!')
        c=Coach.objects.create(first_name='A',last_name='B')
        l=License.objects.create(coach=c,category='B',issue_date=date(2024,5,15),created_by=u)
        self.assertEqual(l.expiry_date,date(2027,5,15))
    def test_leap_day_expiry(self):
        u=User.objects.create_user('admin2',password='StrongPass123!')
        c=Coach.objects.create(first_name='A',last_name='B')
        l=License.objects.create(coach=c,category='B',issue_date=date(2024,2,29),created_by=u)
        self.assertEqual(l.expiry_date,date(2027,2,28))

from django.core.files.uploadedfile import SimpleUploadedFile
from .models import CoachDocument, CustomField, ImportBatch


class PageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('tester', password='StrongPass123!')
        self.client.force_login(self.user)
        CustomField.objects.create(name='Extra', slug='extra')

    def test_every_page_and_main_flows(self):
        for url in ['/', '/coaches/', '/coaches/new/', '/licenses/', '/licenses/new/', '/imports/', '/custom-fields/']:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        # an invalid form keeps what was typed
        r = self.client.post('/coaches/new/', {'first_name': 'Ali', 'last_name': '', 'birth_date': 'x'})
        self.assertContains(r, 'value="Ali"')
        r = self.client.post('/coaches/new/', {'first_name': 'Ali', 'last_name': 'Veli', 'birth_date': '1990-02-03'})
        self.assertEqual(r.status_code, 302)
        coach = Coach.objects.get()
        base = f'/coaches/{coach.pk}/'
        self.assertContains(self.client.get(base), f'/licenses/new/?coach={coach.pk}')
        self.assertContains(self.client.get(base + 'edit/'), '1990-02-03')
        self.assertContains(self.client.get(f'/licenses/new/?coach={coach.pk}'), 'selected')
        self.client.post('/licenses/new/', {'coach': coach.pk, 'category': 'B', 'issue_date': '2026-01-01'})
        self.assertContains(self.client.get('/licenses/'), 'Aktiv')
        self.assertContains(self.client.get(base), 'Aktiv')
        # documents are saved and downloaded; wrong types are refused
        self.client.post(base + 'documents/upload/', {'title': 'T', 'file': SimpleUploadedFile('a.pdf', b'PDFDATA')})
        self.client.post(base + 'documents/upload/', {'title': 'T', 'file': SimpleUploadedFile('a.exe', b'x')})
        doc = CoachDocument.objects.get()
        r = self.client.get(f'/documents/{doc.pk}/')
        self.assertEqual(b''.join(r.streaming_content), b'PDFDATA')
        self.client.post('/imports/upload/', {'file': SimpleUploadedFile('i.csv', b'first_name,last_name\nA,B\n')})
        self.assertEqual(ImportBatch.objects.get().rows_valid, 1)
        self.assertContains(self.client.get('/imports/'), 'i.csv')
        self.assertEqual(self.client.get('/exports/coaches.xlsx').status_code, 200)
        self.client.post(base + 'delete/')
        self.assertContains(self.client.get('/coaches/?archived=1'), coach.affa_id)
        self.client.post(base + 'restore/')
        self.assertContains(self.client.get('/coaches/'), coach.affa_id)
        self.assertEqual(self.client.post('/logout/').status_code, 302)


class RoleAndDeleteTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('boss', password='StrongPass123!')
        self.plain = User.objects.create_user('plain', password='StrongPass123!')
        self.coach = Coach.objects.create(first_name='Ali', last_name='Veli')
        self.lic = License.objects.create(coach=self.coach, category='B', issue_date=date(2026, 1, 1), created_by=self.admin)

    def test_regular_user_cannot_delete_or_manage(self):
        self.client.force_login(self.plain)
        for url in ['/users/', '/custom-fields/', '/exports/coaches.xlsx']:
            self.assertEqual(self.client.get(url).status_code, 403, url)
        for url in [f'/coaches/{self.coach.pk}/delete/', f'/licenses/{self.lic.pk}/delete/']:
            self.assertEqual(self.client.post(url).status_code, 403, url)
        page = self.client.get(f'/coaches/{self.coach.pk}/')
        self.assertNotContains(page, '/delete/')
        self.assertNotContains(self.client.get('/coaches/'), '/users/')
        self.client.post('/coaches/new/', {'first_name': 'N', 'last_name': 'M', 'new_field_name': 'X', 'new_field_type': 'text', 'new_field_value': '1'})
        self.assertFalse(CustomField.objects.exists())

    def test_admin_adds_field_from_coach_form_and_deletes(self):
        self.client.force_login(self.admin)
        url = f'/coaches/{self.coach.pk}/'
        data = {'first_name': 'Ali', 'last_name': 'Veli', 'new_field_name': ['Ana adı'], 'new_field_type': ['text'], 'new_field_value': ['Leyla']}
        self.assertEqual(self.client.post(url + 'edit/', data).status_code, 302)
        self.assertContains(self.client.get(url), 'Leyla')
        self.assertContains(self.client.get(url + 'edit/'), 'Leyla')
        self.assertContains(self.client.get('/coaches/?q=Leyla'), 'Veli')
        field = CustomField.objects.get()
        # the same name again reuses the field
        self.client.post(url + 'edit/', data)
        self.assertEqual(CustomField.objects.count(), 1)
        for action in ['toggle', 'toggle']:
            self.client.post(f'/custom-fields/{field.pk}/', {'action': action})
        self.client.post(f'/custom-fields/{field.pk}/', {'action': 'delete'})
        self.assertFalse(CustomField.objects.exists())
        self.client.post(url + 'documents/upload/', {'title': 'T', 'file': SimpleUploadedFile('a.pdf', b'X')})
        self.client.post(url + 'delete/')
        self.client.post(url + 'purge/')
        self.assertFalse(Coach.objects.exists())
        self.assertFalse(License.objects.exists())
        self.assertFalse(CoachDocument.objects.exists())

    def test_bad_input_is_refused_without_crashing(self):
        self.client.force_login(self.admin)
        r = self.client.post('/coaches/new/', {'first_name': 'A', 'last_name': 'B', 'phone': '1' * 90})
        self.assertEqual(r.status_code, 200)
        r = self.client.post('/coaches/new/', {'first_name': 'A', 'last_name': 'B', 'email': 'nope'})
        self.assertEqual(r.status_code, 200)
        for bad in [{'coach': '', 'category': 'B', 'issue_date': '2026-01-01'}, {'coach': self.coach.pk, 'category': '', 'issue_date': '2026-01-01'}, {'coach': self.coach.pk, 'category': 'B', 'issue_date': '9999-01-01'}]:
            self.assertEqual(self.client.post('/licenses/new/', bad).status_code, 200)
        self.assertEqual(License.objects.count(), 1)

    def test_license_edit(self):
        url = f'/licenses/{self.lic.pk}/edit/'
        self.client.force_login(self.plain)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(f'/licenses/{self.lic.pk}/edit/', {'coach': self.coach.pk, 'category': 'A', 'issue_date': '2026-02-02'})
        self.lic.refresh_from_db()
        self.assertEqual((self.lic.category, self.lic.expiry_date), ('A', date(2029, 2, 2)))

    def test_import_creates_coaches_once(self):
        self.client.force_login(self.admin)
        data = 'Ad;Soyad;Doğum tarixi;FIN\nA;B;25.03.1990;ABC1234\nC;D;;abc1234\n;E;;\n'.encode('utf-8-sig')
        self.client.post('/imports/upload/', {'file': SimpleUploadedFile('i.csv', data)})
        batch = ImportBatch.objects.get()
        self.assertEqual((batch.rows_total, batch.rows_valid), (3, 1))
        self.client.post(f'/imports/{batch.pk}/commit/')
        self.assertEqual(self.client.post(f'/imports/{batch.pk}/commit/').status_code, 404)
        self.assertEqual(Coach.objects.filter(first_name='A', birth_date=date(1990, 3, 25)).count(), 1)
        self.assertContains(self.client.get('/imports/'), 'Sətir 3')
        self.client.post(f'/imports/{batch.pk}/delete/')
        self.assertFalse(ImportBatch.objects.exists())

    def test_users_and_password(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get('/users/'), 'plain')
        self.client.post('/users/', {'username': 'new1', 'password': 'Gzq81!kd-pass', 'role': 'user'})
        new = User.objects.get(username='new1')
        self.assertFalse(new.is_staff)
        self.client.post(f'/users/{new.pk}/', {'action': 'role'})
        new.refresh_from_db()
        self.assertTrue(new.is_staff)
        self.client.post(f'/users/{new.pk}/', {'action': 'delete'})
        self.client.post(f'/users/{self.admin.pk}/', {'action': 'delete'})
        self.assertEqual(User.objects.count(), 2)
        self.client.post('/account/', {'old': 'StrongPass123!', 'new': 'Another!Pass-99'})
        self.assertEqual(self.client.get('/users/').status_code, 200)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password('Another!Pass-99'))


class ProfileAndExcelTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('boss', password='StrongPass123!')
        self.client.force_login(self.admin)
        self.coach = Coach.objects.create(first_name='=1+1', last_name='Veli')

    def picture(self):
        out = io.BytesIO()
        Image.new('RGB', (900, 900), 'blue').save(out, 'PNG')
        return SimpleUploadedFile('p.png', out.getvalue(), content_type='image/png')

    def test_photo_jobs_trainings_and_excel(self):
        url = f'/coaches/{self.coach.pk}/'
        data = {'first_name': '=1+1', 'last_name': 'Veli', 'photo': self.picture()}
        self.assertEqual(self.client.post(url + 'edit/', data).status_code, 302)
        r = self.client.get(url + 'photo/')
        self.assertEqual(Image.open(io.BytesIO(b''.join(r.streaming_content))).size, (600, 600))
        bad = {'first_name': 'A', 'last_name': 'B', 'photo': SimpleUploadedFile('p.png', b'nope')}
        self.assertEqual(self.client.post(url + 'edit/', bad).status_code, 200)
        self.client.post(url + 'jobs/', {'club': 'Neftchi', 'position': 'Coach', 'start_date': '2025-01-01'})
        self.client.post(url + 'jobs/', {'club': 'Bad', 'start_date': '2025-01-01', 'end_date': '2024-01-01'})
        self.client.post(url + 'trainings/', {'title': 'CPD', 'date': '2026-03-01', 'hours': '7,5'})
        for hours in ['abc', 'NaN', '-1']:
            self.client.post(url + 'trainings/', {'title': 'X', 'date': '2026-03-01', 'hours': hours})
        self.assertEqual((Employment.objects.count(), Training.objects.count()), (1, 1))
        page = self.client.get(url)
        self.assertContains(page, 'Neftchi')
        self.assertContains(page, '/ 15 saat')
        License.objects.create(coach=self.coach, category='UEFA B', issue_date=date(2026, 1, 1))
        for query in ['', '?status=active&category=UEFA+B', '?status=none', '?q=Veli']:
            self.assertEqual(self.client.get('/coaches/' + query).status_code, 200)
        self.assertContains(self.client.get('/'), 'Veli')
        book = load_workbook(io.BytesIO(self.client.get('/exports/coaches.xlsx').content))
        self.assertEqual(book.sheetnames, ['Məşqçilər', 'Lisenziyalar', 'İş yerləri', 'Təlimlər'])
        cell = book['Məşqçilər']['B2']
        self.assertEqual((cell.value, cell.data_type), ('=1+1', 's'))
        self.assertEqual(self.client.get('/imports/template.xlsx').status_code, 200)
        self.client.post(f'/jobs/{Employment.objects.get().pk}/delete/')
        self.client.post(f'/trainings/{Training.objects.get().pk}/delete/')
        self.assertEqual((Employment.objects.count(), Training.objects.count()), (0, 0))


class AutofillAndFormsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('boss', password='StrongPass123!')
        self.client.force_login(self.admin)
        CustomField.objects.create(name='Boy', slug='boy')

    def test_reading_text_and_labels(self):
        found, unused = parse_text('Soyadı / Surname\nMƏMMƏDOV\nAdı / Name\nANAR\nAtasının adı: Rauf oğlu\nDoğulduğu tarix 05.03.1988\nFİN: 1ABC234\nBoy: 180\nsalam', ['Boy'])
        self.assertEqual((found['first_name'], found['last_name'], found['father_name'], found['birth_date'], found['fin_reference'], found['custom:Boy']), ('Anar', 'Məmmədov', 'Rauf', '1988-03-05', '1ABC234', '180'))
        self.assertEqual(unused, ['salam'])

    def test_photo_is_read(self):
        image = Image.new('RGB', (1400, 500), 'white')
        draw = ImageDraw.Draw(image)
        for number, line in enumerate(['Telefon: +994 50 123 45 67', 'FIN: 7234567', 'Email: anar@mail.az']):
            draw.text((60, 60 + number * 130), line, fill='black', font=ImageFont.load_default(size=56))
        out = io.BytesIO()
        image.save(out, 'JPEG')
        r = self.client.post('/coaches/new/', {'action': 'autofill', 'source': SimpleUploadedFile('s.jpg', out.getvalue())})
        self.assertContains(r, '7234567')

    def test_autofill_form_import_and_documents(self):
        r = self.client.post('/coaches/new/', {'action': 'autofill', 'text': 'Ad: Anar\nSoyad: Test'})
        self.assertContains(r, 'value="Anar"')
        self.assertEqual(Coach.objects.count(), 0)
        files = [SimpleUploadedFile('a.txt', 'Ad: Bir\nSoyad: Bir\nRəng: ağ'.encode()), SimpleUploadedFile('b.csv', 'Ad Soyad;Boy;Rəng;E-poçt\nİki Oğuz;181;ağ;səhv\n'.encode('utf-8-sig'))]
        self.client.post('/imports/upload/', {'file': files})
        self.assertEqual(ImportBatch.objects.count(), 2)
        page = self.client.get('/imports/')
        self.assertContains(page, 'Bu sütunlar əlavə olunmadı: Rəng')
        self.assertContains(page, 'Bu sətirlər əlavə olunmadı')
        table = ImportBatch.objects.get(original_name='b.csv')
        self.client.post(f'/imports/{table.pk}/commit/')
        coach = Coach.objects.get(first_name='Oğuz', last_name='İki')
        self.assertEqual((coach.email, coach.custom_values.get().value), ('', '181'))
        single = ImportBatch.objects.get(status='review')
        self.assertContains(self.client.get(f'/coaches/new/?batch={single.pk}'), 'value="Bir"')
        self.client.post('/coaches/new/', {'batch': single.pk, 'first_name': 'Bir', 'last_name': 'Bir'})
        single.refresh_from_db()
        self.assertEqual(single.status, 'committed')
        url = f'/coaches/{coach.pk}/'
        docs = [SimpleUploadedFile('x.docx', self.word('Telefon: 050 111 22 33')), SimpleUploadedFile('y.pdf', b'broken')]
        self.client.post(url + 'documents/upload/', {'file': docs, 'fill': '1'})
        coach.refresh_from_db()
        self.assertEqual((coach.documents.count(), coach.phone), (2, '050 111 22 33'))

    def word(self, text):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>' + text + '</w:t></w:r></w:p></w:body></w:document>')
        return out.getvalue()

    def test_google_forms(self):
        self.assertContains(self.client.get('/integrations/'), form_token())
        anonymous = Client(enforce_csrf_checks=True)
        body = {'token': 'wrong', 'answers': {'Ad': 'Form', 'Soyad': 'Cavab'}}
        self.assertEqual(anonymous.post('/api/forms/', json.dumps(body), content_type='application/json').status_code, 403)
        self.assertEqual(anonymous.post('/api/forms/', 'x', content_type='application/json').status_code, 400)
        body['token'] = form_token()
        self.assertEqual(anonymous.post('/api/forms/', json.dumps(body), content_type='application/json').status_code, 200)
        batch = ImportBatch.objects.get()
        self.assertEqual((batch.rows_valid, Coach.objects.count()), (1, 0))
        self.client.post(f'/imports/{batch.pk}/commit/')
        self.assertEqual(Coach.objects.get().first_name, 'Form')


class ClickableThingsTests(TestCase):
    def test_dashboard_filters_and_category_list(self):
        self.client.force_login(User.objects.create_superuser('boss', password='StrongPass123!'))
        coach = Coach.objects.create(first_name='Ali', last_name='Veli')
        page = self.client.get('/licenses/new/')
        self.assertContains(page, '<option>UEFA Pro</option>')
        self.client.post('/licenses/new/', {'coach': coach.pk, 'category': '', 'category_other': 'AFC B', 'issue_date': '2026-01-01'})
        self.assertEqual(License.objects.get().category, 'AFC B')
        self.assertContains(self.client.get('/coaches/?status=valid'), 'Veli')
        self.assertNotContains(self.client.get('/coaches/?status=soon'), 'Veli')
        self.assertContains(self.client.get('/licenses/?status=active'), 'class="current"')


class SecurityTests(TestCase):
    def test_login_is_blocked_after_five_failures(self):
        from django.contrib.auth.models import User
        User.objects.create_user('u1', password='Correct-pass-123')
        for _ in range(5):
            self.client.post('/login/', {'username': 'u1', 'password': 'wrong'}, secure=True)
        r = self.client.post('/login/', {'username': 'u1', 'password': 'Correct-pass-123'}, secure=True)
        self.assertContains(r, 'Çox sayda')
        self.assertNotIn('_auth_user_id', self.client.session)


class BackupTests(TestCase):
    def test_zip_backup_endpoint_is_removed(self):
        from django.contrib.auth.models import User
        self.client.force_login(User.objects.create_user('plain2', password='x'))
        self.assertEqual(self.client.get('/exports/backup.zip', secure=True).status_code, 404)
        self.client.force_login(User.objects.create_superuser('boss2', password='x'))
        self.assertEqual(self.client.get('/exports/backup.zip', secure=True).status_code, 404)

class NoticeTests(TestCase):
    def test_notices_need_token_and_are_sent_once(self):
        import os
        from datetime import timedelta
        from unittest import mock
        from django.utils import timezone
        from .models import Coach, License
        coach = Coach.objects.create(first_name='Ali', last_name='Veli')
        soon = timezone.localdate() + timedelta(days=20)
        License.objects.create(coach=coach, category='B', issue_date=soon.replace(year=soon.year - 3))
        env = {'CRON_TOKEN': 't', 'TELEGRAM_BOT_TOKEN': 'a', 'TELEGRAM_CHAT_ID': 'b',
               'BREVO_API_KEY': 'c', 'EMAIL_FROM': 'd@e.az', 'NOTIFY_EMAILS': 'f@g.az'}
        with mock.patch.dict(os.environ, env), mock.patch('registry.notify._post') as post:
            self.assertEqual(self.client.post('/tasks/notify/', secure=True).status_code, 403)
            for _ in range(2):
                r = self.client.post('/tasks/notify/', secure=True, HTTP_X_CRON_TOKEN='t')
                self.assertEqual(r.status_code, 200)
            self.assertEqual(post.call_count, 2)


class FixTests(TestCase):
    def test_regular_user_cannot_see_imports(self):
        from django.contrib.auth.models import User
        self.client.force_login(User.objects.create_user('plain3', password='x'))
        self.assertEqual(self.client.get('/imports/', secure=True).status_code, 403)

    def test_admin_page_login_is_limited(self):
        from django.contrib.auth.models import User
        User.objects.create_superuser('boss3', password='Correct-pass-123')
        for _ in range(5):
            self.client.post('/admin/login/', {'username': 'boss3', 'password': 'wrong'}, secure=True)
        self.client.post('/admin/login/', {'username': 'boss3', 'password': 'Correct-pass-123'}, secure=True)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_security_email_uses_brevo(self):
        import os
        from unittest import mock
        from .security_notifications import send_security_email
        with mock.patch.dict(os.environ, {'BREVO_API_KEY': 'k', 'EMAIL_FROM': 'a@b.az'}), \
                mock.patch('registry.security_notifications.threading.Thread') as thread:
            self.assertTrue(send_security_email('Uğurlu giriş', 'x'))
            self.assertFalse(send_security_email('coach_saved', 'x'))
            thread.assert_called_once()


class LicenseFieldTests(TestCase):
    def test_new_field_is_saved_and_shown(self):
        from django.contrib.auth.models import User
        from .models import Coach, License
        self.client.force_login(User.objects.create_superuser('boss4', password='x'))
        coach = Coach.objects.create(first_name='Ali', last_name='Veli')
        self.client.post('/licenses/new/', {'coach': coach.pk, 'category': 'UEFA B', 'issue_date': '2025-01-10',
                         'new_extra_name': 'Kurs yeri', 'new_extra_value': 'Baki-kurs'}, secure=True)
        self.assertEqual(License.objects.get().extra, {'Kurs yeri': 'Baki-kurs'})
        for url in (f'/coaches/{coach.pk}/', f'/licenses/{License.objects.get().pk}/edit/'):
            self.assertContains(self.client.get(url, secure=True), 'Baki-kurs')
        self.assertContains(self.client.get('/licenses/', secure=True), 'Kurs yeri')
        self.assertContains(self.client.get('/licenses/', secure=True), 'Baki-kurs')
        for url in ('/licenses/', '/coaches/'):
            self.assertContains(self.client.get(url, secure=True), '＋ Xana')


class CertificateTests(TestCase):
    def test_qr_page_is_public_and_private_data_stays_hidden(self):
        from django.contrib.auth.models import User
        from django.core.signing import Signer
        from django.utils import timezone
        from .models import Coach, License
        coach = Coach.objects.create(first_name='Ali', last_name='Veli', fin_reference='SECRET1')
        lic = License.objects.create(coach=coach, category='UEFA B', issue_date=timezone.localdate())
        url = f'/verify/{Signer(salt="license-certificate").sign(lic.pk)}/'
        r = self.client.get(url, secure=True)
        self.assertContains(r, 'Etibarlıdır')
        self.assertNotContains(r, 'SECRET1')
        self.assertContains(self.client.get(f'/verify/{lic.pk}:forged/', secure=True), 'tapılmadı')
        self.client.force_login(User.objects.create_superuser('boss5', password='x'))
        self.assertContains(self.client.get(f'/licenses/{lic.pk}/certificate/', secure=True), 'data:image/svg+xml')
