"""Индивидуальные наблюдения Walkie Route. Публичный результат содержит агрегаты."""
import csv
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import NormalDist

FIELDS = (
    "sample_kind", "experiment", "protocol_version", "participant_key", "arm",
    "window_start", "window_end", "as_of", "outcome", "paid_at",
    "price_kopecks", "refund_kopecks", "cost_kopecks",
)
# Названия веток задают направление сравнения: опыт минус контроль.
EXPERIMENTS = {
    "I1": ("Готовый маршрут", "Увеличивает ли готовый маршрут долю вышедших в намеченное окно?",
           "Обычный поиск", "Готовый маршрут", "Вышли"),
    "I2": ("Объяснение маршрута", "Повышает ли объяснение долю вышедших по предложенному маршруту?",
           "Нейтральное описание", "Связь с запросом", "Пошли по маршруту"),
    "I3": ("Цена следующего маршрута", "Повышает ли более низкая цена долю купивших следующий маршрут?",
           "Высокая цена", "Низкая цена", "Купили"),
}


@dataclass(frozen=True)
class Observation:
    arm: str
    outcome: str
    price: int | None
    margin: int | None


def timestamp(row, key):
    value = row[key]
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.utcoffset() is None:
            raise ValueError
        return dt
    except ValueError:
        raise ValueError(f"{key} — ожидается дата со временем и часовым поясом") from None


def kopecks(row, key):
    value = row[key]
    if not value:
        return None
    if not value.isascii() or not value.isdigit() or len(value) > 15:
        raise ValueError(f"{key} — ожидается неотрицательное целое число копеек")
    return int(value)


def parse_row(row):
    arm = row["arm"]
    if arm not in {"control", "treatment"}:
        raise ValueError("arm должен быть control или treatment")
    start, end, as_of = (timestamp(row, key) for key in ("window_start", "window_end", "as_of"))
    if start >= end:
        raise ValueError("дата окончания окна должна быть позже начала")
    outcome = row["outcome"]
    if outcome not in {"", "yes", "no"} or (outcome and as_of < end):
        raise ValueError("ожидается пустой outcome до закрытия окна и yes/no либо пропуск после него")
    if not outcome:
        outcome = "pending" if as_of < end else "missing"

    price = margin = None
    if row["experiment"] == "I3":
        price, refund, cost = (kopecks(row, key) for key in ("price_kopecks", "refund_kopecks", "cost_kopecks"))
        if not price:
            raise ValueError("у каждого назначения И3 должна быть положительная цена")
        if outcome == "yes":
            if not start <= timestamp(row, "paid_at") < end:
                raise ValueError("покупка И3 должна быть подтверждена в пределах окна")
        elif row["paid_at"] or refund:
            raise ValueError("для возврата или времени оплаты нужен подтверждённый платёж")
        if refund is not None and refund > price:
            raise ValueError("возврат превышает цену маршрута")
        if outcome in {"yes", "no"} and refund is not None and cost is not None:
            margin = (price if outcome == "yes" else 0) - refund - cost
    elif any(row[key] for key in ("paid_at", "price_kopecks", "refund_kopecks", "cost_kopecks")):
        raise ValueError("платёжные поля заполняются только для И3")
    return Observation(arm, outcome, price, margin), as_of, end - start


def read_observations(path):
    groups = defaultdict(list)
    versions, cutoffs, prices = {}, {}, {}
    seen, periods = set(), set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if len(reader.fieldnames or []) != len(FIELDS) or set(reader.fieldnames or ()) != set(FIELDS):
            raise ValueError("столбцы файла должны соответствовать шаблону route_observations_template.csv")
        for raw in reader:
            try:
                if None in raw or None in raw.values():
                    raise ValueError("проверьте число полей")
                row = {key: value.strip() for key, value in raw.items()}
                if row["sample_kind"] in {"qa", "internal", "sandbox"}:
                    continue
                if row["sample_kind"] != "live" or row["experiment"] not in EXPERIMENTS:
                    raise ValueError("неизвестный тип выборки или исследования")
                exp = row["experiment"]
                version = row["protocol_version"]
                if not version or versions.setdefault(exp, version) != version:
                    raise ValueError("нужна одна версия протокола на гипотезу")
                key = (exp, row["participant_key"])
                if not key[1] or key in seen:
                    raise ValueError("нужен уникальный код участника в пределах гипотезы")
                obs, cutoff, duration = parse_row(row)
                if cutoffs.setdefault(exp, cutoff) != cutoff:
                    raise ValueError("дата среза должна быть общей внутри гипотезы")
                if exp == "I3":
                    periods.add(duration)
                    if len(periods) > 1:
                        raise ValueError("длительность окна покупки должна быть общей")
                    if prices.setdefault(obs.arm, obs.price) != obs.price:
                        raise ValueError("внутри ветки И3 должны совпадать цены")
                groups[exp].append(obs)
                seen.add(key)
            except ValueError as error:
                raise ValueError(f"Строка {reader.line_num}. {error}.") from None
    if len(prices) == 2 and prices["treatment"] >= prices["control"]:
        raise ValueError("Цена в опытной ветке И3 должна быть ниже контрольной.")
    return groups, cutoffs


def wilson(success, total):
    z = NormalDist().inv_cdf(0.975)
    p = success / total
    c = 1 + z * z / total
    center = (p + z * z / (2 * total)) / c
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / c
    return max(0, center - half), min(1, center + half)


def percent(value):
    return f"{100 * value:.1f}".replace(".", ",")


def rubles(kopecks_value):
    return f"{kopecks_value / 100:.2f} ₽".replace(".", ",")


def comparison(treatment, control):
    if not treatment or not control:
        return "Для сравнения нужны назначения в обеих ветках."
    intervals = []
    for group in (treatment, control):
        yes = sum(o.outcome == "yes" for o in group)
        unknown = sum(o.outcome in {"pending", "missing"} for o in group)
        intervals.append((yes / len(group), (yes + unknown) / len(group)))
    (t, t_max), (c, c_max) = intervals
    if t != t_max or c != c_max:
        return f"Возможная разность с учётом всех неизвестных исходов: от {percent(t - c_max)} до {percent(t_max - c)} п.п."
    t_low, t_high = wilson(sum(o.outcome == "yes" for o in treatment), len(treatment))
    c_low, c_high = wilson(sum(o.outcome == "yes" for o in control), len(control))
    difference = t - c
    low = difference - math.hypot(t - t_low, c_high - c)
    high = difference + math.hypot(t_high - t, c - c_low)
    return (f"Разность «опыт − контроль» {percent(difference)} п.п. "
            f"95% ДИ Ньюкомба от {percent(low)} до {percent(high)} п.п.")


def card(exp, observations, cutoff=None, error=None):
    title, question, control, treatment, positive = EXPERIMENTS[exp]
    columns = ["Ветка", "Назначено", positive, "Без исхода после окна", "Окно открыто", "Доля от назначенных"]
    if exp == "I3":
        columns.extend(["Цена", "Маржа на назначенного"])
    notes, rows = [], []
    arms = {arm: [o for o in observations if o.arm == arm] for arm in ("control", "treatment")}
    for label, group in ((control, arms["control"]), (treatment, arms["treatment"])):
        n = len(group)
        yes = sum(o.outcome == "yes" for o in group)
        missing = sum(o.outcome == "missing" for o in group)
        pending = sum(o.outcome == "pending" for o in group)
        rate = "—"
        if n:
            if pending or missing:
                rate = f"{percent(yes / n)}–{percent((yes + missing + pending) / n)} %"
            else:
                lo, hi = wilson(yes, n)
                rate = f"{percent(yes / n)} % ({percent(lo)}–{percent(hi)})"
        row = [label, str(n), str(yes), str(missing), str(pending), rate]
        if exp == "I3":
            margins = [o.margin for o in group if o.margin is not None]
            row.extend([rubles(group[0].price) if n else "—",
                        rubles(sum(margins) / n) if n and len(margins) == n else "—"])
        rows.append(row)
    if error:
        notes.append(error)
    elif observations:
        notes.append(comparison(arms["treatment"], arms["control"]))
        notes.append(f"Срез на {cutoff.isoformat(timespec='minutes')}.")
    else:
        notes.append("Загрузите полевой реестр назначений и исходов в route_observations.csv.")
    notes.append("При полном наблюдении в скобках указан 95% ДИ Уилсона. При открытых окнах или пропусках показаны пределы возможной доли.")
    if exp == "I3":
        notes.append("Маржа = (оплаты − возвраты − затраты) / все назначенные. Для расчёта нужны сверенные суммы по каждой записи ветки.")
    if error:
        rows = []
    return {"id": exp, "title": title, "question": question, "unit": "Назначенный участник",
            "source": "Реестр Route · полевой срез", "status": "Ошибка импорта" if error else "Полевые данные" if observations else "Нет наблюдений",
            "columns": columns, "rows": rows, "notes": notes}


def load_route(data_dir: Path) -> list:
    """Прочитать полный срез регистра Route. При ошибке не возвращать частичную оценку."""
    try:
        groups, cutoffs = read_observations(data_dir / "route_observations.csv")
    except FileNotFoundError:
        groups, cutoffs = {}, {}
    except (csv.Error, UnicodeError, OSError):
        return [card(exp, [], error="Не удалось прочитать CSV. Проверьте права доступа, кодировку UTF-8 и формат файла.") for exp in EXPERIMENTS]
    except ValueError as error:
        return [card(exp, [], error=str(error)) for exp in EXPERIMENTS]
    return [card(exp, groups.get(exp, []), cutoffs.get(exp)) for exp in EXPERIMENTS]
