"""Conditions with independently checkable listing evidence; no inferred addresses."""
from __future__ import annotations

import re
from olly.models import Listing
from olly.location_normalization import object_location, normalize_location_text

ABOVE_GROUND = 'не на уровне земли'
NOT_FIRST = 'не первый этаж'
TAMA_COMPLETED = 'дом после ТАМА'
NEW_OR_GOOD_CONDITION = 'новый дом или хорошее состояние'
JAFFA_WITH_NEIGHBORS = 'география: Яффо и соседние районы'
# Bounded operational interpretation of nearby south-west Tel Aviv neighborhoods.
JAFFA_NEIGHBOR_IDS = {'florentin', 'neve_tzedek', 'neve_ofer', 'shapira', 'kiryat_shalom'}
JAFFA_OR_NORTH_BAT_YAM = 'география: Яффо или север Бат-Яма'
BATHROOM_PREFIX = 'санузлы: '
FLOOR_LIFT_PREFIX = 'этаж до '
FLOOR_LIFT_SUFFIX = ' или лифт'
NUMBERS = {'первого':1,'второго':2,'третьего':3,'четвертого':4,'четвёртого':4,'пятого':5}
FLOOR_OR_LIFT = re.compile(r'(?:не\s+выше|до)\s*(\d+|первого|второго|третьего|четв[её]ртого|пятого)\s*этаж\w*\s+(?:или|либо)\s+(?:есть\s+)?лифт', re.I)
BATHROOM_REQUEST = re.compile(r'\b([1-9])\s*сануз(?:ел|л)\w*', re.I)
BATHROOM_EVIDENCE = re.compile(r'\b([1-9])\s*(?:сануз(?:ел|л)\w*|bathrooms?|(?:חדרי\s+)?ש[י]?רותים|חדרי\s+רחצה)\b', re.I)
LIFT_POSITIVE = re.compile(r'\bлифт\w*|\belevator\b|מעלית', re.I)
LIFT_NEGATIVE = re.compile(r'без\s+лифта|лифта\s+нет|no\s+elevator|without\s+(?:an?\s+)?elevator|(?:ללא|אין)\s+מעלית',re.I)


def extract_conditions(text: str) -> tuple[str, ...]:
    result=[]
    floor=FLOOR_OR_LIFT.search(text)
    if floor:
        n=int(floor.group(1)) if floor.group(1).isdigit() else NUMBERS[floor.group(1).lower()]
        result.append(f'{FLOOR_LIFT_PREFIX}{n}{FLOOR_LIFT_SUFFIX}')
    if re.search(r'не\s+(?:на|в)\s+(?:уровне\s+земли|нулевом\s+этаже)|не\s+нулевой\s+этаж',text,re.I):
        result.append(ABOVE_GROUND)
    if re.search(r'не\s+(?:на\s+)?(?:первом|первый|1)\s*этаж',text,re.I):
        result.append(NOT_FIRST)
    bathrooms=BATHROOM_REQUEST.search(text)
    if bathrooms: result.append(BATHROOM_PREFIX+bathrooms.group(1))
    if re.search(r'нов\w*\s+дом\w*\s+или\s+(?:в\s+)?хорош\w*\s+состояни\w*',text,re.I):
        result.append(NEW_OR_GOOD_CONDITION)
    elif re.search(r'дом\s+после\s+там[ыа]|после\s+ТАМА',text,re.I): result.append(TAMA_COMPLETED)
    if re.search(r'яффо',text,re.I) and re.search(r'север\w*\s+бат[ -]?ям',text,re.I):
        result.append(JAFFA_OR_NORTH_BAT_YAM)
    if re.search(r'яффо',text,re.I) and re.search(r'соседн\w*\s+район',text,re.I):
        result.append(JAFFA_WITH_NEIGHBORS)
    return tuple(result)


def bathrooms_in_listing(text: str) -> int | None:
    values={int(m.group(1)) for m in BATHROOM_EVIDENCE.finditer(text)}
    if re.search(r'\b(?:שני|שתי)\s+(?:חדרי\s+)?(?:שירותים|רחצה)\b',text): values.add(2)
    # A repeated title/description is harmless. Conflicting counts are unknown.
    return next(iter(values)) if len(values)==1 else None


def check_conditions(preferences: list[str], listing: Listing):
    rejected=[]; deviations=[]
    text='\n'.join((listing.title,listing.summary,listing.raw_text))
    for pref in preferences:
        if pref==ABOVE_GROUND:
            if listing.floor is None: deviations.append(('major','этаж не указан; требуется выше уровня земли'))
            elif listing.floor<=0: rejected.append('объявление на уровне земли или ниже')
        elif pref==NOT_FIRST:
            if listing.floor is None: deviations.append(('major','этаж не указан; первый этаж исключён'))
            elif listing.floor==1: rejected.append('первый этаж исключён запросом')
            elif listing.floor==0 and ABOVE_GROUND not in preferences:
                deviations.append(('major','нулевой этаж: нужно уточнить, допустим ли он'))
        elif pref.startswith(FLOOR_LIFT_PREFIX) and pref.endswith(FLOOR_LIFT_SUFFIX):
            number=pref[len(FLOOR_LIFT_PREFIX):-len(FLOOR_LIFT_SUFFIX)]
            if not re.fullmatch(r'\d{1,3}',number):
                deviations.append(('major','не удалось проверить ограничение этажа'));continue
            limit=int(number)
            negative=bool(LIFT_NEGATIVE.search(text))
            lift=not negative and ('лифт' in listing.features or bool(LIFT_POSITIVE.search(text)))
            if lift or (listing.floor is not None and listing.floor<=limit): continue
            if listing.floor is not None and listing.floor>limit and negative:
                rejected.append(f'этаж выше {limit}, лифта нет')
            else: deviations.append(('major',f'условие этажа до {limit} или лифта не подтверждено'))
        elif pref.startswith(BATHROOM_PREFIX):
            number=pref[len(BATHROOM_PREFIX):]
            if not re.fullmatch(r'[1-9]',number):
                deviations.append(('major','не удалось проверить число санузлов'));continue
            wanted=int(number);found=bathrooms_in_listing(text)
            if found is None: deviations.append(('major',f'число санузлов требует проверки: нужно {wanted}'))
            elif found!=wanted: rejected.append(f'санузлов {found} вместо {wanted}')
        elif pref==NEW_OR_GOOD_CONDITION:
            state=re.sub(r'не\s+требует\s+(?:капитального\s+)?ремонта|לא\s+(?:צריך|דורש)\s+שיפוץ|no\s+renovation\s+needed','в хорошем состоянии',text,flags=re.I)
            state=re.sub(r'не\s+после\s+ремонта|לא\s+משופצ\w*','',state,flags=re.I)
            bad=re.search(r'(?:требует|нужен)\s+(?:капитальн\w*\s+)?ремонт\w*|аварийн\w*|ветх(?:ий|ом)|(?:דרוש|דורש|צריך)\s+שיפוץ|\bneeds?\s+renovation\b',state,re.I)
            good=re.search(r'нов(?:ый|ом)\s+дом|хорош\w*\s+состояни\w*|отличн\w*\s+состояни\w*|после\s+(?:капитального\s+)?ремонта|свеж\w*\s+ремонт|משופצ\w*|במצב\s+(?:טוב|מצוין|שמור)|בניין\s+חדש|בנין\s+חדש|\brenovated\b|\bgood\s+condition\b|\bwell\s+maintained\b',state,re.I)
            if bad: rejected.append('указано плохое состояние или необходимость ремонта')
            elif not good and not {'после ремонта','новый дом'}.intersection(listing.features):
                deviations.append(('major','новый дом или хорошее состояние не подтверждены'))
        elif pref==TAMA_COMPLETED:
            completed=re.search(r'(?:после|after)\s*(?:ТАМА|tama)|(?:אחרי|לאחר|עבר)\s*תמ["״]?א|אחרי\s+תמא',text,re.I)
            ongoing=re.search(r'(?:в\s+процессе|близится\s+к\s+завершению|undergoing).{0,35}(?:там|tama)|בשלבי\s+(?:סיום|ביצוע)\s+תמ|טרם\s+הסתיימ',text,re.I)
            negative=re.search(r'не\s+после\s+там|לא\s+(?:עבר|אחרי)\s*תמ|not\s+after\s+tama',text,re.I)
            if not completed or ongoing or negative: deviations.append(('major','завершённая ТАМА не подтверждена'))
        elif pref in {JAFFA_OR_NORTH_BAT_YAM, JAFFA_WITH_NEIGHBORS}:
            if pref == JAFFA_WITH_NEIGHBORS and JAFFA_OR_NORTH_BAT_YAM in preferences:
                continue
            if listing.city=='Тель-Авив':
                region=' '.join(filter(None,[listing.district,listing.neighborhood,listing.location_district_id,listing.location_neighborhood_id]))
                loc = object_location(listing)
                neighbor = JAFFA_WITH_NEIGHBORS in preferences and (loc.neighborhood_id in JAFFA_NEIGHBOR_IDS or normalize_location_text(region).neighborhood_id in JAFFA_NEIGHBOR_IDS)
                if not neighbor and loc.district_id!='yafo' and not re.search(r'\b(?:яффо|יפו|yafo|jaffa)\b',region,re.I):
                    rejected.append('Яффо или соседний район не подтверждены' if JAFFA_WITH_NEIGHBORS in preferences else 'Яффо не подтверждено; остальные районы Тель-Авива не запрошены')
            elif listing.city=='Бат-Ям' and JAFFA_OR_NORTH_BAT_YAM in preferences:
                region=' '.join(filter(None,[listing.district,listing.neighborhood,listing.location,text]))
                if re.search(r'юг\w*\s+бат[ -]?ям|ב?דרום\s+בת[ -]?ים|south(?:ern)?\s+bat[ -]?yam',region,re.I):
                    rejected.append('юг Бат-Яма не запрошен')
                elif object_location(listing).district_id != 'north_bat_yam' and not re.search(r'север\w*\s+(?:част\w*\s+)?бат[ -]?ям|ב?צפון\s+(?:העיר|בת[ -]?ים)|north(?:ern)?\s+bat[ -]?yam',region,re.I):
                    deviations.append(('major','север Бат-Яма не подтверждён'))
            else: rejected.append('город вне запрошенной географии')
    return rejected,deviations


def contains_only_handled_details(text: str, preferences: list[str]) -> bool:
    if re.search(r'район|улиц|кибуц|залог|депозит|уточн|там[ыа]',text,re.I): return False
    conditions=extract_conditions(text)
    return bool(conditions) and all(c in preferences for c in conditions)
