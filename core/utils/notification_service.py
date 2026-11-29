import random
from datetime import datetime, timedelta
from core.constants.colors import AppColors
from core.database.repository import ChecklistRepository

try:
    from flet_android_notifications import FletAndroidNotifications
except ImportError:
    FletAndroidNotifications = None


class NotificationService:
    # Фиксированные ID уведомлений для удобной перезаписи и отмены (защита от спама)
    ID_MORNING_TODAY = 101
    ID_MORNING_TOMORROW = 102
    ID_EVENING_TODAY = 201
    ID_EVENING_TOMORROW = 202
    ID_PLANT_CARE = 301

    MORNING_PHRASES = [
        "Доброе утро! На сегодня запланировано задач: {count}. Отличный день для прогресса!",
        "Новый день — новые шаги к целям. Сегодня в плане {count} задач.",
        "Пора заглянуть в чек-лист: на сегодня подготовлено {count} пунктов.",
    ]

    EVENING_PHRASES = [
        "Осталось всего {left} задач до идеального дня и бонуса монет!",
        "Не забудьте отметить прогресс перед сном — осталось выполнить: {left}.",
        "Финишная прямая! Закройте оставшиеся {left} задач, чтобы порадовать растение.",
    ]

    PLANT_PHRASES = [
        "{name} хочет пить! Загляните полить его, чтобы рост не замедлялся.",
        "Влажность почвы снизилась — {name} ждёт капельку воды и заботы.",
        "Пора освежить листья! {name} скучает без вашего внимания.",
    ]

    def __init__(self, repo: ChecklistRepository):
        self.repo = repo
        self.plugin = FletAndroidNotifications() if FletAndroidNotifications else None

    async def request_permissions(self) -> bool:
        try:
            granted = await self.plugin.request_permissions()
            return bool(granted)
        except Exception:
            return False

    async def cancel_all(self) -> None:
        for nid in (
            self.ID_MORNING_TODAY,
            self.ID_MORNING_TOMORROW,
            self.ID_EVENING_TODAY,
            self.ID_EVENING_TOMORROW,
            self.ID_PLANT_CARE,
        ):
            try:
                await self.plugin.cancel_notification(nid)
            except Exception:
                pass

    @staticmethod
    def _parse_time_for_date(
        base_date: datetime, time_str: str, fallback: str = "09:00"
    ) -> datetime:
        try:
            parsed = datetime.strptime(time_str, "%H:%M").time()
        except (TypeError, ValueError):
            parsed = datetime.strptime(fallback, "%H:%M").time()

        return base_date.replace(
            hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0
        )

    async def sync_notifications(self) -> None:
        """Пересчитывает и обновляет расписание уведомлений с защитой от дублей и спама."""
        settings = self.repo.get_notification_settings()
        if not settings["enabled"]:
            await self.cancel_all()
            return

        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        tomorrow_dt = now + timedelta(days=1)
        tomorrow_str = tomorrow_dt.strftime("%Y-%m-%d")

        # --- 1. УТРЕННЯЯ СВОДКА ---
        morning_today = self._parse_time_for_date(now, settings["morning_time"])
        today_tasks = self.repo.get_tasks_for_date(today_str, now.isoweekday())

        if morning_today > now and today_tasks:
            msg = random.choice(self.MORNING_PHRASES).format(count=len(today_tasks))
            await self._schedule_safe(
                nid=self.ID_MORNING_TODAY,
                title="План на сегодня",
                body=msg,
                when=morning_today,
            )
        else:
            await self._cancel_safe(self.ID_MORNING_TODAY)

        morning_tomorrow = self._parse_time_for_date(tomorrow_dt, settings["morning_time"])
        tomorrow_tasks = self.repo.get_tasks_for_date(tomorrow_str, tomorrow_dt.isoweekday())
        if tomorrow_tasks:
            msg = random.choice(self.MORNING_PHRASES).format(count=len(tomorrow_tasks))
            await self._schedule_safe(
                nid=self.ID_MORNING_TOMORROW,
                title="План на сегодня",
                body=msg,
                when=morning_tomorrow,
            )
        else:
            await self._cancel_safe(self.ID_MORNING_TOMORROW)

        # --- 2. ВЕЧЕРНИЙ ДОЖИМ (только если есть невыполненные задачи) ---
        evening_today = self._parse_time_for_date(
            now, settings["evening_time"], fallback="20:00"
        )
        incomplete_today = [t for t in today_tasks if t["is_completed"] == 0]

        if evening_today > now and incomplete_today:
            msg = random.choice(self.EVENING_PHRASES).format(left=len(incomplete_today))
            await self._schedule_safe(
                nid=self.ID_EVENING_TODAY,
                title="Незавершённые задачи",
                body=msg,
                when=evening_today,
            )
        else:
            # Все задачи закрыты или время уже прошло — отменяем, чтобы не спамить!
            await self._cancel_safe(self.ID_EVENING_TODAY)

        evening_tomorrow = self._parse_time_for_date(
            tomorrow_dt, settings["evening_time"], fallback="20:00"
        )
        if tomorrow_tasks:
            msg = random.choice(self.EVENING_PHRASES).format(left=len(tomorrow_tasks))
            await self._schedule_safe(
                nid=self.ID_EVENING_TOMORROW,
                title="Вечерняя проверка задач",
                body=msg,
                when=evening_tomorrow,
            )
        else:
            await self._cancel_safe(self.ID_EVENING_TOMORROW)

        # --- 3. НАПОМИНАНИЕ О РАСТЕНИИ ---
        if settings["plant_enabled"]:
            plant = self.repo.get_plant_state()
            hydration = int(plant.get("hydration", 80))
            plant_name = plant.get("plant_name") or "Росток"

            # Если влажность низкая (< 45%), напоминаем через 2 часа (или завтра днём)
            if hydration < 45:
                remind_at = now + timedelta(hours=2)
                if remind_at.hour >= 22 or remind_at.hour < 9:
                    remind_at = tomorrow_dt.replace(hour=12, minute=0, second=0, microsecond=0)
                msg = random.choice(self.PLANT_PHRASES).format(name=plant_name)
                await self._schedule_safe(
                    nid=self.ID_PLANT_CARE,
                    title="Забота о растении",
                    body=msg,
                    when=remind_at,
                )
            else:
                await self._cancel_safe(self.ID_PLANT_CARE)
        else:
            await self._cancel_safe(self.ID_PLANT_CARE)

    async def _schedule_safe(self, nid: int, title: str, body: str, when: datetime) -> None:
        try:
            await self.plugin.schedule_notification(
                notification_id=nid,
                title=title,
                body=body,
                scheduled_time=when,
                channel_id="checklist_reminders",
                channel_name="Напоминания чек-листа",
                channel_description="Утренние сводки, вечерние напоминания и уход за растением",
                importance="high",
                color=AppColors.PRIMARY,
            )
        except Exception:
            pass

    async def _cancel_safe(self, nid: int) -> None:
        try:
            await self.plugin.cancel_notification(nid)
        except Exception:
            pass
