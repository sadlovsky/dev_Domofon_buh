"""Перевірка правил із вивантаження. Запуск з кореня проєкту через python3 tests/test_warehouse_access.py."""

import itertools
import re
import sqlite3
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


ROLE = ET.parse("Roles/БухгалтерОбмеженийСкладом/Ext/Rights.xml")
OBJECTS = {o.findtext("{*}name"): o for o in ROLE.findall("{*}object")}
TEMPLATES = {t.findtext("{*}name"): t.findtext("{*}condition")
             for t in ROLE.findall("{*}restrictionTemplate")}
READ, RECEIPT, ISSUE = "ДоступныеСклады", "СкладыДляПоступления", "СкладыДляРасхода"
MODIFY = ("Insert", "Update", "Delete")
ACCOUNT_REPORT = Path("Reports/ОборотноСальдоваяВедомостьПоСчету")
ACCOUNT_SCHEMA = ET.parse(ACCOUNT_REPORT / "Templates/ОсновнаяСхемаКомпоновкиДанных/Ext/Template.xml")


def rights(name):
    if name not in OBJECTS:
        return {}
    return {r.findtext("{*}name"): r for r in OBJECTS[name].findall("{*}right")
            if r.findtext("{*}value") == "true"}


def restriction(name, operation):
    conditions = rights(name)[operation].findall("{*}restrictionByCondition")
    # Виняток без умови для окремих полів може розкрити назву чи номер.
    if len(conditions) != 1 or conditions[0].find("{*}field") is not None:
        raise AssertionError((name, operation))
    return " ".join(conditions[0].findtext("{*}condition").split())


def allowed(name, operation, org, fields, permissions):
    """Обчислюємо фактичний вираз ролі для одного документа. org є результатом шаблону організації."""
    text = restriction("Document." + name, operation)
    template = "ОсновноеУсловие" + ("Чтение" if operation == "Read" else "Запись")
    prefix = f'#{template}("Организация") И '
    if not text.startswith(prefix):
        raise AssertionError(text)
    expr = text[len(prefix):]
    # Зовнішні дужки охоплюють диз'юнкцію складів переміщення.
    if expr.startswith("("):
        expr = expr[1:-1]

    def member(term):
        match = re.fullmatch(r"ТекущаяТаблица\.(\w+) В \(&(\w+)\)", term)
        if not match:
            raise AssertionError(term)
        return fields[match[1]] in permissions[match[2]]

    return org and any(all(member(item) for item in clause.split(" И "))
                       for clause in expr.split(" ИЛИ "))


class WarehouseAccess(unittest.TestCase):
    def test_ordinary_application_startup(self):
        # ПриНачалеРаботыСистемы створює БИ навіть без доступу до бухгалтерських звітів.
        self.assertEqual(set(rights("DataProcessor.БухгалтерскиеИтоги")), {"Use"})
        for name in ("ПанельФункций", "ДополнительнаяИнформация", "БыстроеОсвоение", "Почта"):
            self.assertTrue({"Use", "View"}.issubset(rights("DataProcessor." + name)), name)

    def test_catalog_and_session(self):
        self.assertEqual(restriction("Catalog.Склады", "Read").split("ГДЕ ")[1],
                         "ТекущаяТаблица.Ссылка В (&ВидимыеСклады)")
        for name in ("Catalog.Склады", "Catalog.ГруппыПользователей"):
            self.assertFalse(set(MODIFY).intersection(rights(name)))
        for param in (READ, RECEIPT, ISSUE, "ВидимыеСклады"):
            self.assertEqual(set(rights("SessionParameter." + param)), {"Get"})
        for template in ("ОсновноеУсловиеЧтение", "ОсновноеУсловиеЗапись"):
            self.assertIn("ВидыОбъектовДоступа.Организации", TEMPLATES[template])
            self.assertIn("&ГруппыТекущегоПользователя", TEMPLATES[template])
        self.assertIn(".Запись = ИСТИНА", TEMPLATES["ОсновноеУсловиеЗапись"])

    def test_directions_and_organization(self):
        receipt = {"ПоступлениеТоваровУслуг", "ОприходованиеТоваров", "ВозвратТоваровОтПокупателя",
                   "АвансовыйОтчет", "ПоступлениеИзПереработки"}
        issue = {"РеализацияТоваровУслуг", "СписаниеТоваров", "ТребованиеНакладная", "ПередачаТоваров",
                 "ВозвратТоваровПоставщику", "ПередачаМалоценныхАктивовВЭксплуатацию", "ВводВЭксплуатациюОС",
                 "ПередачаОборудованияВМонтаж", "ОтчетОРозничныхПродажах", "СчетНаОплатуПокупателю"}
        both = {"ИнвентаризацияТоваровНаСкладе", "КомплектацияНоменклатуры", "ПереоценкаТоваровВРознице",
                "ОтчетПроизводстваЗаСмену", "ИзменениеНалоговогоНазначенияЗапасов"}
        actual = {p.stem for p in Path("Documents").glob("*.xml")
                  if any(a.findtext("{*}Properties/{*}Name") == "Склад"
                         for a in ET.parse(p).findall("*/{*}ChildObjects/{*}Attribute"))}
        self.assertEqual(actual, receipt | issue | both)
        for name, org, wh, op in itertools.product(actual, [True, False], ["view", "in", "out", "all", "other", ""], ("Read", *MODIFY)):
            grants = {READ: {"view", "in", "out", "all"}, RECEIPT: {"in", "all"}, ISSUE: {"out", "all"}}
            valid = {"all"}
            if op == "Read":
                valid.update({"view", "in", "out"})
            elif name in receipt:
                valid.add("in")
            elif name in issue:
                valid.add("out")
            self.assertEqual(allowed(name, op, org, {"Склад": wh}, grants), org and wh in valid,
                             (name, org, wh, op))

    def test_transfer(self):
        grants = {READ: {"A", "B", "C"}, ISSUE: {"A"}, RECEIPT: {"B"}}
        for org, src, dest, op in itertools.product([True, False], "ABCD", "ABCD", ("Read", *MODIFY)):
            expected = (src != "D" or dest != "D") if op == "Read" else (src == "A" and dest == "B")
            self.assertEqual(allowed("ПеремещениеТоваров", op, org,
                                     {"СкладОтправитель": src, "СкладПолучатель": dest}, grants),
                             org and expected, (org, src, dest, op))

    def test_journals(self):
        transfer = restriction("DocumentJournal.СкладскиеДокументы", "Read")
        self.assertIn("Склад В (&ДоступныеСклады) ИЛИ ТекущаяТаблица.СкладПолучатель В (&ДоступныеСклады)", transfer)
        self.assertFalse(rights("DocumentJournal.ЖурналОпераций"))
        for path in Path("DocumentJournals").glob("*.xml"):
            if path.stem in {"ЖурналОпераций", "СкладскиеДокументы"}:
                continue
            for ref in ET.parse(path).findall(".//{*}RegisteredDocuments/{*}Item"):
                doc = ref.text.split(".")[-1]
                attrs = ET.parse(f"Documents/{doc}.xml").findall("*/{*}ChildObjects/{*}Attribute")
                if any(a.findtext("{*}Properties/{*}Name") == "Склад" for a in attrs):
                    cond = restriction("DocumentJournal." + path.stem, "Read")
                    self.assertIn(f"КАК Документ.{doc}).Склад В (&ДоступныеСклады)", cond)

    def test_report_entry_points(self):
        self.assertEqual(set(rights("Report.ЗалишкиНаСкладі")), {"Use", "View"})
        self.assertEqual(set(rights("Report." + ACCOUNT_REPORT.name)), {"Use", "View"})
        for name in ("Report.ОборотноСальдоваяВедомость", "Report.АнализСубконто",
                     "Report.ОборотноСальдоваяВедомостьПоСчетуХозрасчетный",
                     "Report.ОборотноСальдоваяВедомостьПоСчетуНалоговый",
                     "Report.КарточкаСчета", "Report.УниверсальныйОтчетПоМетаданным", "DataProcessor.КонсольОтчетов"):
            self.assertNotIn("Use", rights(name))
        self.assertNotIn("View", rights("AccountingRegister.Хозрасчетный"))
        self.assertNotIn("InteractiveOpenExtReports", rights("Configuration.БухгалтерияДляУкраины"))
        server = Path("CommonModules/ОбщегоНазначенияВызовСервера/Ext/Module.bsl").read_text()
        query = server.split("Функция ОстаткиИЛимитыСклада(")[1].split("КонецФункции")[0]
        self.assertLess(query.index("ПроверитьДоступКОстаткам"), query.index("Запрос.Выполнить"))
        self.assertIn("Субконто2 = &Склад", query)
        self.assertIn("НоменклатураСкладськіЛіміти.Склад = &Склад", query)

    def test_account_report_parameters(self):
        params = {p.findtext("{*}name"): p for p in ACCOUNT_SCHEMA.findall("{*}parameter")}
        for name in ("БезОграниченияПоСкладам", READ):
            self.assertEqual(params[name].findtext("{*}useRestriction"), "true")
        self.assertEqual(params["БезОграниченияПоСкладам"].findtext("{*}value"), "false")
        self.assertEqual(params[READ].findtext("{*}valueListAllowed"), "true")
        self.assertEqual(params[READ].findtext("{*}value"), "Справочник.Склады.ПустаяСсылка")
        module = (ACCOUNT_REPORT / "Ext/ObjectModule.bsl").read_text()
        output = module.split("Процедура СформироватьОтчет(")[1].split("КонецПроцедуры")[0]
        self.assertIn("ОграниченПоСкладам = НастройкаПравДоступа.ОграниченПоСкладам()", output)
        self.assertIn("ПараметрыСеанса.ДоступныеСклады.Количество() = 0", output)
        setup = output.index("УстановитьДоступКСкладам(НастройкаКомпоновкиДанных.ПараметрыДанных")
        self.assertLess(output.index("КомпоновщикНастроек.ЗагрузитьНастройки"), setup)
        self.assertLess(setup, output.index("СтандартныеОтчеты.ВывестиОтчет"))
        self.assertIn('УстановитьЗначениеПараметра("БезОграниченияПоСкладам", НЕ ОграниченПоСкладам)', module)
        self.assertIn("Для Каждого Склад Из ПараметрыСеанса.ДоступныеСклады Цикл", module)
        self.assertIn('УстановитьЗначениеПараметра("ДоступныеСклады", Склады)', module)

    def test_account_report_drilldown(self):
        common = Path("CommonModules/СтандартныеОтчеты/Ext/Module.bsl").read_text()
        drilldown = common.split("Процедура ОбработкаРасшифровкиСтандартногоОтчета(")[1].split("КонецПроцедуры")[0]
        card = drilldown.split("Если ФормироватьКарточкуСчета Тогда")[1].split("Отчеты.КарточкаСчета.ПолучитьФорму")[0]
        self.assertIn('Если НЕ ПравоДоступа("Использование", Метаданные.Отчеты.КарточкаСчета)', card)
        self.assertIn("Возврат;", card)

    def test_account_report_totals(self):
        # Беремо умову віртуальної таблиці до застосування користувацьких відборів СКД.
        queries = [ds.findtext("{*}query") for ds in ACCOUNT_SCHEMA.findall("{*}dataSet")]
        query, = [q for q in queries if q and "РегистрБухгалтерии." in q]
        self.assertTrue(query.startswith("ВЫБРАТЬ РАЗРЕШЕННЫЕ"))
        self.assertEqual(restriction("AccountingRegister.Хозрасчетный", "Read"),
                         '#ОсновноеУсловиеЧтение("Организация")')
        condition = " ".join(query.split()).split("Счет В ИЕРАРХИИ (&Счет), ,")[1].split("{(Валюта)")[0]
        # Виконуємо фактичний булевий вираз на тестових рядках замість імітації звіту 1С.
        sql = condition.replace("&БезОграниченияПоСкладам", ":all_wh").replace(" ИЛИ ", " OR ")
        sql = sql.replace(" И ", " AND ").replace(" В (&ДоступныеСклады)", " IN (SELECT wh FROM grants)")
        sql = sql.replace("ЗНАЧЕНИЕ(Справочник.Склады.ПустаяСсылка)", "''")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE grants (wh TEXT)")
        db.execute("CREATE TABLE balances (Субконто1, Субконто2, Субконто3, amount)")
        db.executemany("INSERT INTO balances VALUES (?,?,?,?)", [
            ("A", None, None, 1), ("товар", "B", None, 2), ("товар", "партія", "A", 4),
            ("товар", "C", None, 8), ("товар", "", None, 16), ("товар", None, None, 32)])
        for warehouses, unrestricted, total in [
                (["A", "B"], False, 7), (["A"], False, 5), (["B"], False, 2),
                ([], False, 0), ([""], False, 0), ([], True, 63)]:
            db.execute("DELETE FROM grants")
            db.executemany("INSERT INTO grants VALUES (?)", [(wh,) for wh in warehouses])
            actual, = db.execute("SELECT COALESCE(SUM(amount),0) FROM balances WHERE " + sql,
                                 {"all_wh": unrestricted}).fetchone()
            self.assertEqual(actual, total, (warehouses, unrestricted))
            if not unrestricted:
                # Збережений відбір за недоступним складом звужує весь вираз, включно з першою позицією.
                rows, = db.execute("SELECT COUNT(*) FROM balances WHERE " + sql + " AND Субконто2 = 'C'",
                                   {"all_wh": False}).fetchone()
                self.assertEqual(rows, 0)


if __name__ == "__main__":
    unittest.main()
