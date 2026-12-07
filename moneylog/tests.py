from decimal import Decimal
import datetime
from pathlib import Path
from django.test import TestCase, RequestFactory
from django.contrib.auth.models import User
from django.contrib.admin.sites import AdminSite
from django.contrib.messages.storage.fallback import FallbackStorage
from django.forms import RadioSelect
from django.utils import timezone
from .models import Account, Category, Movement
from .forms import MovementForm, TransferForm
from .admin import MovementAdmin


class TransferTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_superuser(username='admin', password='password123')
        self.account_from = Account.objects.create(name='Conto Corrente', user=self.user, status=Account.Status.MAIN)
        self.account_to = Account.objects.create(name='Conto Risparmio', user=self.user, status=Account.Status.OPEN)
        self.category = Category.objects.create(name='Giroconto', user=self.user, active=True)
        self.site = AdminSite()
        self.admin = MovementAdmin(Movement, self.site)

    def test_service_worker_response_is_javascript_and_not_cacheable(self):
        response = self.client.get('/sw.js')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/javascript')
        self.assertIn('no-cache', response['Cache-Control'])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn("const CACHE_NAME = 'moneylog-v2';", response.content.decode())

    def test_service_worker_waits_and_only_removes_moneylog_caches(self):
        service_worker = (Path(__file__).parent.parent / 'templates' / 'sw.js').read_text()

        self.assertIn("const CACHE_NAME = 'moneylog-v2';", service_worker)
        self.assertNotIn('skipWaiting()', service_worker)
        self.assertNotIn('clients.claim()', service_worker)
        self.assertIn("cache.startsWith('moneylog-') && cache !== CACHE_NAME", service_worker)

    def test_service_worker_registrations_bypass_http_cache(self):
        project_root = Path(__file__).parent.parent
        for template in (
            project_root / 'templates' / 'admin' / 'base_site.html',
            project_root / 'templates' / 'unfold' / 'layouts' / 'skeleton.html',
        ):
            with self.subTest(template=template):
                self.assertIn("updateViaCache: 'none'", template.read_text())

    def test_movement_form_defaults_to_expense_and_applies_sign(self):
        form = MovementForm()
        self.assertEqual(form.fields['movement_type'].initial, 'expense')
        self.assertEqual(
            list(form.fields['movement_type'].choices),
            [('income', 'Entrata +'), ('expense', 'Uscita −')],
        )

        form = MovementForm(data={
            'amount': '125.00',
            'movement_type': 'expense',
            'description': 'Spesa',
            'date': '2026-08-25',
            'account': self.account_from.pk,
            'category': self.category.pk,
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['amount'], Decimal('-125.00'))

        form = MovementForm(data={
            'amount': '-75.00',
            'movement_type': 'income',
            'description': 'Entrata',
            'date': '2026-08-25',
            'account': self.account_from.pk,
            'category': self.category.pk,
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['amount'], Decimal('75.00'))

    def test_movement_form_shows_existing_type_and_absolute_amount(self):
        movement = Movement.objects.create(
            account=self.account_from,
            amount=Decimal('75.00'),
            date=datetime.date(2026, 8, 25),
            description='Entrata',
        )
        form = MovementForm(instance=movement)

        self.assertEqual(form['movement_type'].value(), 'income')
        self.assertEqual(form['amount'].value(), Decimal('75.00'))

    def test_admin_movement_form_includes_type_radio(self):
        request = self.factory.get('/')
        request.user = self.user
        form_class = self.admin.get_form(request)

        self.assertIn('movement_type', form_class.base_fields)
        self.assertIsInstance(form_class.base_fields['movement_type'].widget, RadioSelect)
        self.assertEqual(
            form_class.base_fields['movement_type'].widget.attrs['class'],
            'movement-type-selector',
        )

    def test_transfer_form_validation(self):
        req = self.factory.get('/')
        req.user = self.user

        # Test same account validation error
        form_same = TransferForm(
            req,
            data={
                'from_account': self.account_from.pk,
                'to_account': self.account_from.pk,
                'amount': '100.00',
                'date': timezone.localdate().strftime('%Y-%m-%d'),
                'description': 'Test',
                '_form_submitted': True,
            }
        )
        self.assertFalse(form_same.is_valid())
        self.assertIn("devono essere diversi", str(form_same.errors))

        # Test valid transfer form
        form_valid = TransferForm(
            req,
            data={
                'from_account': self.account_from.pk,
                'to_account': self.account_to.pk,
                'amount': '250.00',
                'date': timezone.localdate().strftime('%Y-%m-%d'),
                'description': 'Spostamento fondi',
                '_form_submitted': True,
            }
        )
        self.assertTrue(form_valid.is_valid())

    def test_make_transfer_action(self):
        post_data = {
            'from_account': str(self.account_from.pk),
            'to_account': str(self.account_to.pk),
            'amount': '500.00',
            'date': '2026-08-25',
            'description': 'Giroconto mensile',
            '_form_submitted': 'True',
        }
        req = self.factory.post('/', data=post_data)
        req.user = self.user
        setattr(req, 'session', 'session')
        messages = FallbackStorage(req)
        setattr(req, '_messages', messages)

        response = self.admin.make_transfer(req)
        self.assertEqual(response.status_code, 302)

        out_mov = Movement.objects.get(account=self.account_from)
        in_mov = Movement.objects.get(account=self.account_to)

        self.assertEqual(out_mov.amount, Decimal('-500.00'))
        self.assertEqual(in_mov.amount, Decimal('500.00'))
        self.assertEqual(out_mov.related_movement, in_mov)
        self.assertEqual(in_mov.related_movement, out_mov)

    def test_make_transfer_action_htmx(self):
        post_data = {
            'from_account': str(self.account_from.pk),
            'to_account': str(self.account_to.pk),
            'amount': '300.00',
            'date': '2026-08-25',
            'description': 'Giroconto HTMX',
            '_form_submitted': 'True',
        }
        req = self.factory.post('/admin/moneylog/movement/make_transfer/', data=post_data, HTTP_HX_REQUEST='true')
        req.user = self.user
        setattr(req, 'session', 'session')
        messages = FallbackStorage(req)
        setattr(req, '_messages', messages)

        response = self.admin.make_transfer(req)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get('HX-Redirect'), '/admin/moneylog/movement/')

    def test_sync_save_model(self):
        req = self.factory.get('/')
        req.user = self.user

        out_mov = Movement.objects.create(
            account=self.account_from,
            amount=Decimal('-100.00'),
            date=datetime.date(2026, 8, 20),
            description='Giroconto'
        )
        in_mov = Movement.objects.create(
            account=self.account_to,
            amount=Decimal('100.00'),
            date=datetime.date(2026, 8, 20),
            description='Giroconto',
            related_movement=out_mov
        )
        out_mov.related_movement = in_mov
        out_mov.save()

        # Update out_mov amount and date in admin save_model
        out_mov.amount = Decimal('-150.00')
        out_mov.date = datetime.date(2026, 8, 21)
        self.admin.save_model(req, out_mov, form=None, change=True)

        in_mov.refresh_from_db()
        self.assertEqual(in_mov.amount, Decimal('150.00'))
        self.assertEqual(in_mov.date, datetime.date(2026, 8, 21))

    def test_sync_delete_model(self):
        req = self.factory.get('/')
        req.user = self.user

        out_mov = Movement.objects.create(
            account=self.account_from,
            amount=Decimal('-100.00'),
            date=datetime.date(2026, 8, 20),
            description='Giroconto'
        )
        in_mov = Movement.objects.create(
            account=self.account_to,
            amount=Decimal('100.00'),
            date=datetime.date(2026, 8, 20),
            description='Giroconto',
            related_movement=out_mov
        )
        out_mov.related_movement = in_mov
        out_mov.save()

        self.admin.delete_model(req, out_mov)

        self.assertFalse(Movement.objects.filter(pk=out_mov.pk).exists())
        self.assertFalse(Movement.objects.filter(pk=in_mov.pk).exists())


class AccountGroupingTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_superuser(username='opt_user', password='password123')
        self.acc_active_b = Account.objects.create(name='B Conto Attivo', user=self.user, status=Account.Status.OPEN)
        self.acc_active_a = Account.objects.create(name='A Conto Attivo', user=self.user, status=Account.Status.MAIN)
        self.acc_closed_z = Account.objects.create(name='Z Conto Chiuso', user=self.user, status=Account.Status.CLOSED)
        self.acc_closed_c = Account.objects.create(name='C Conto Chiuso', user=self.user, status=Account.Status.CLOSED)
        self.site = AdminSite()
        self.admin = MovementAdmin(Movement, self.site)

    def test_grouped_model_choice_field(self):
        from .forms import GroupedModelChoiceField
        field = GroupedModelChoiceField(queryset=Account.objects.filter(user=self.user), empty_label=None)
        choices = list(field.choices)

        self.assertEqual(len(choices), 2)
        group1_label, group1_choices = choices[0]
        group2_label, group2_choices = choices[1]

        self.assertEqual(group1_label, 'Attivi')
        self.assertEqual(group2_label, 'Chiusi')

        group1_names = [name for val, name in group1_choices]
        group2_names = [name for val, name in group2_choices]

        self.assertEqual(group1_names, ['A Conto Attivo', 'B Conto Attivo'])
        self.assertEqual(group2_names, ['C Conto Chiuso', 'Z Conto Chiuso'])

    def test_account_group_dropdown_filter(self):
        from .admin import AccountGroupDropdownFilter
        req = self.factory.get('/admin/moneylog/movement/')
        req.user = self.user
        field = Movement._meta.get_field('account')
        filter_inst = AccountGroupDropdownFilter(field, req, {}, Movement, self.admin, 'account')
        choices = filter_inst.field_choices(field, req, self.admin)

        self.assertEqual(len(choices), 2)
        group1_label, group1_choices = choices[0]
        group2_label, group2_choices = choices[1]

        self.assertEqual(group1_label, 'Attivi')
        self.assertEqual(group2_label, 'Chiusi')

        group1_names = [name for pk, name in group1_choices]
        group2_names = [name for pk, name in group2_choices]

        self.assertEqual(group1_names, ['A Conto Attivo', 'B Conto Attivo'])
        self.assertEqual(group2_names, ['C Conto Chiuso', 'Z Conto Chiuso'])

    def test_user_related_dropdown_filter_alphabetical(self):
        from .admin import UserRelatedDropdownFilter
        Category.objects.create(name='Zebra', user=self.user)
        Category.objects.create(name='Alimentari', user=self.user)
        Category.objects.create(name='Bollette', user=self.user)

        req = self.factory.get('/admin/moneylog/movement/')
        req.user = self.user
        field = Movement._meta.get_field('category')
        filter_inst = UserRelatedDropdownFilter(field, req, {}, Movement, self.admin, 'category')
        choices = filter_inst.field_choices(field, req, self.admin)
        names = [name for pk, name in choices]
        self.assertEqual(names, ['Alimentari', 'Bollette', 'Zebra'])


class ProvisionAdminTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_superuser(username='provision_admin', password='password123')
        self.site = AdminSite()
        from .admin import ProvisionAdmin
        from .models import Provision
        self.admin = ProvisionAdmin(Provision, self.site)

    def test_provision_form_fields_order(self):
        self.assertEqual(self.admin.fields, ('amount', 'description', 'date'))

    def test_provision_initial_date(self):
        req = self.factory.get('/admin/moneylog/provision/add/')
        req.user = self.user
        initial = self.admin.get_changeform_initial_data(req)
        self.assertIn('date', initial)
        self.assertEqual(initial['date'], timezone.localdate())


