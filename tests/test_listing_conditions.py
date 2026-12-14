import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from olly.db import Database
from olly.parsing import parse_query
from olly.matcher import match_listing_for_delivery
from olly.listing_conditions import ABOVE_GROUND, NOT_FIRST, TAMA_COMPLETED, JAFFA_OR_NORTH_BAT_YAM, bathrooms_in_listing
from test_query_requirements import listing


class ListingConditionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=Database(Path(self.tmp.name)/'test.db');self.db.init();self.db.upsert_user(1,1,None,'Test')

    def match(self,text,candidate):
        sid=self.db.create_search(1,parse_query(text))
        return match_listing_for_delivery(self.db.get_search_row(sid),candidate)

    def test_ground_floor_is_rejected_despite_other_matching_features(self):
        q='Тель Авив 3 комнаты до 9000 не в уровне земли не 1 этаж'
        self.assertFalse(self.match(q,listing(floor=0,features=['мамад'])).is_match)
        self.assertFalse(self.match(q,listing(floor=1)).is_match)
        self.assertEqual(self.match(q,listing(floor=2)).quality,'excellent')
        self.assertEqual(self.match(q,listing(floor=None)).quality,'compromise')

    def test_floor_or_elevator_checks_both_branches(self):
        q='Тель Авив 3 комнаты до 9000 не выше третьего этажа или лифт'
        self.assertFalse(parse_query(q).elevator)
        self.assertEqual(self.match(q,listing(floor=3)).quality,'excellent')
        self.assertEqual(self.match(q,listing(floor=8,features=['лифт'])).quality,'excellent')
        self.assertEqual(self.match(q,listing(floor=4)).quality,'compromise')
        self.assertFalse(self.match(q,listing(floor=4,raw_text='без лифта',features=['лифт'])).is_match)
        self.assertEqual(self.match(q,listing(floor=None,features=['лифт'])).quality,'excellent')

    def test_unknown_broker_does_not_receive_an_exact_match_label(self):
        q='Тель Авив 3 комнаты до 9000 без маклера'
        self.assertEqual(self.match(q,listing()).quality,'good')
        self.assertEqual(self.match(q,listing(features=['без агента'])).quality,'excellent')

    def test_bathroom_count_is_explicit_not_guessed_from_showers_or_dates(self):
        for text in ['2 שירותים','2 חדרי שירותים','2 חדרי רחצה','два санузла, 2 bathrooms']:
            self.assertEqual(bathrooms_in_listing(text),2)
        for text in ['2 מקלחות','2 комнаты','въезд 2 декабря','2 שירותים, 1 санузел']:
            self.assertIsNone(bathrooms_in_listing(text))
        q='Тель Авив 3 комнаты до 9000 2 санузла'
        self.assertEqual(self.match(q,listing(raw_text='2 שירותים')).quality,'excellent')
        self.assertFalse(self.match(q,listing(raw_text='1 bathroom')).is_match)
        self.assertEqual(self.match(q,listing()).quality,'compromise')

    def test_completed_tama_is_not_ongoing_work_or_new_renovation(self):
        q='Тель Авив 3 комнаты до 9000 дом после тамы'
        self.assertEqual(self.match(q,listing(raw_text='בניין מחודש אחרי תמ"א 38')).quality,'excellent')
        self.assertEqual(self.match(q,listing(raw_text='בניין בשלבי סיום תמ"א 38')).quality,'compromise')
        self.assertEqual(self.match(q,listing(raw_text='Новый ремонт')).quality,'compromise')
        self.assertEqual(self.match(q,listing(raw_text='Не после ТАМА')).quality,'compromise')

    def test_malformed_model_preferences_do_not_crash_delivery(self):
        for preference in ['санузлы: два','этаж до третьего или лифт']:
            q=parse_query('Тель Авив 3 комнаты до 9000');q.important_preferences.append(preference)
            sid=self.db.create_search(1,q)
            self.assertEqual(match_listing_for_delivery(self.db.get_search_row(sid),listing()).quality,'compromise')

    def test_changing_city_removes_previous_composite_scope(self):
        from olly.search_flow import merge_queries
        q=merge_queries(parse_query('Яффо или север Бат ям 3 комнаты до 9000'),parse_query('Хайфа'))
        self.assertEqual(q.city,'Хайфа')
        self.assertNotIn(JAFFA_OR_NORTH_BAT_YAM,q.important_preferences)

    def test_add_north_bat_yam_keeps_existing_jaffa_even_after_ai_patch(self):
        from olly.search_flow import merge_queries
        from olly.search_contract import apply_evidenced_fields,ConditionEvidence
        base=parse_query('Яффо до 4000');patch=parse_query('Добавь север бат ям')
        q=merge_queries(base,patch)
        self.assertEqual(set(q.city_options),{'Тель-Авив','Бат-Ям'})
        self.assertIn(JAFFA_OR_NORTH_BAT_YAM,q.important_preferences)
        q=apply_evidenced_fields(q,patch,[ConditionEvidence('city_options',patch.raw_query)])
        self.assertEqual(set(q.city_options),{'Тель-Авив','Бат-Ям'})

    def test_composite_geography_does_not_expand_to_all_tel_aviv(self):
        q='Яффо или север Бат ям 3 комнаты до 9000'
        self.assertFalse(self.match(q,listing(district='Флорентин',location_district_id='south_tel_aviv')).is_match)
        self.assertTrue(self.match(q,listing(district='Яффо',location_district_id='yafo')).is_match)
        self.assertEqual(self.match(q,listing(city='Бат-Ям',location='Бат-Ям',raw_text='דירה בצפון בת ים')).quality,'excellent')
        self.assertEqual(self.match(q,listing(city='Бат-Ям',location='Бат-Ям')).quality,'compromise')
        self.assertFalse(self.match(q,listing(city='Бат-Ям',location='Бат-Ям',raw_text='דירה בדרום בת ים')).is_match)
        self.assertFalse(self.match(q,listing(city='Холон',location='Холон')).is_match)
