from datetime import date
from django.test import TestCase
from django.contrib.auth.models import User
from .models import Coach, License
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
        self.user = User.objects.create_user('tester', password='StrongPass123!')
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
        self.assertEqual(self.client.get('/exports/coaches.csv').status_code, 200)
        self.client.post(base + 'delete/')
        self.assertContains(self.client.get('/coaches/?archived=1'), coach.affa_id)
        self.client.post(base + 'restore/')
        self.assertContains(self.client.get('/coaches/'), coach.affa_id)
        self.assertEqual(self.client.post('/logout/').status_code, 302)
