import enum
import datetime
import argparse
import csv
from typing import Optional
from uuid import UUID, uuid4
import json
from contextlib import contextmanager
import io
from importlib.metadata import version

from pydantic import BaseModel, Field, computed_field
from nicegui import app, ui

from muncher.backup_save import BackupSave

def make_updateable_prop(internal_name: str, T):
    def setx(self, value: T):
        setattr(self, internal_name, value)
        self.on_updated()

    def getx(self) -> T:
        return getattr(self, internal_name)

    return computed_field(property(fget=getx, fset=setx))


class Test(BaseModel):
    internal_value: bool = Field(default=False, exclude=True)

    foo = make_updateable_prop("internal_value", bool)

    def on_updated(self):
        print("called on_updated")


class Participant(BaseModel):
    uid: UUID = Field(default_factory=uuid4)
    names: dict[str, str]
    add_default: bool = False
    note: str = ""

    reservations: "Reservation" = Field(default_factory=list, exclude=True)

    def all_names(self) -> str:
        return "/".join((n for n in self.names.values() if n))

class Event(BaseModel):
    uid: UUID = Field(default_factory=uuid4)
    date: datetime.date
    
    reservations: "Reservation" = Field(default_factory=list, exclude=True)

    statistics: dict = Field(default_factory=lambda: {"total": 0, "expected": 0, "cancelled": 0, "shows": 0, "noshows": 0}, exclude=True)

    def calculate_statistics(self) -> dict:
        total = sum((r.counter.count_max for r in self.reservations))
        expected = sum((r.counter.count for r in self.reservations))
        shows = sum((r.counter.showed for r in self.reservations))
        noshows = expected - shows
        cancelled = total - expected

        self.statistics.update({"total": total, "expected": expected, "cancelled": cancelled, "shows": shows, "noshows": noshows})


class Counter(BaseModel):
    count: int = 1
    count_max: int = 1
    showed: int = 0

    def can_cancel(self) -> bool:
        return self.count > 0

    def can_add_showed(self):
        return self.showed < self.count

    def can_remove_showed(self):
        return self.showed > 0


class Reservation(BaseModel):
    uid: UUID = Field(default_factory=uuid4)
    added_time: datetime.datetime = Field(default_factory=datetime.datetime.now)
    source: Optional[str]

    counter_internal: Counter = Field(default_factory=Counter)
    counter = make_updateable_prop("counter_internal", Counter)

    """
    count_internal: int = 1
    count_max_internal: int = 1
    showed_internal: int = 0

    count = make_updateable_prop("count_internal", int)
    count_max = make_updateable_prop("count_max_internal", int)
    showed = make_updateable_prop("showed_internal", int)
    """


    def on_updated(self):
        self.event.calculate_statistics()

    def add_one(self):
        self.counter = self.counter.model_copy(update=dict(count=self.counter.count+1, count_max=max(self.counter.count+1, self.counter.count_max)))
        print(self.counter)

    def cancel_one(self):
        if self.counter.can_cancel():
            self.counter = self.counter.model_copy(update=dict(count=self.counter.count-1, showed=min(self.counter.count-1, self.counter.showed)))

    def add_showed(self):
        if self.counter.can_add_showed():
            self.counter = self.counter.model_copy(update=dict(showed=self.counter.showed+1))

    def remove_showed(self):
        if self.counter.can_remove_showed():
            self.counter = self.counter.model_copy(update=dict(showed=self.counter.showed-1))

    note: str = ""

    event_uid: UUID
    participant_uid: UUID

    event: Optional[Event] = Field(exclude=True, default=None)
    participant: Optional[Participant] = Field(exclude=True, default=None)
    
    @staticmethod
    def make(event: Event, participant: Participant, source: str="TODO", **kwargs):
        r = Reservation(event_uid = event.uid, participant_uid=participant.uid, event=event, participant=participant, source=source, **kwargs)
        event.reservations.append(r)
        participant.reservations.append(r)
        return r

    def connect(self):
        self.event.reservations.append(self)
        self.participant.reservations.append(self)

class Model(BaseModel):
    sources: list[str] = list()
    known_names: list[str] = list()
    participants: list[Participant] = list()
    events: list[Event] = list()
    reservations: list[Reservation] = list()

    auto_purge_participants: bool = False
    auto_remove_events: bool = False
    auto_remove_events_after_days: int = 365

    def object_by_uid(self, objects, uid: UUID):
        for o in objects:
            if o.uid == uid:
                return o
        else:
            raise KeyError(uid)

    def event_by_uid(self, uid: UUID) -> Event:
        return self.object_by_uid(self.events, uid)

    def participant_by_uid(self, uid: UUID) -> Participant:
        return self.object_by_uid(self.participants, uid)

    def reservation_by_uid(self, uid: UUID) -> Reservation:
        return self.object_by_uid(self.reservations, uid)
    
    def event_by_date(self, date: datetime.date|str):
        if isinstance(date, str):
            date = datetime.date.fromisoformat(date)
        for e in self.events:
            if e.date == date:
                return e
        else:
            raise KeyError(date)

    def get_reservation(self, event: Event, participant: Participant):
        for r in self.reservations:
            if r.event == event and r.participant == participant:
                return r
        else:
            raise KeyError()

    def get_participant_by_name(self, name: str, name_source: str) -> Participant:
        for p in self.participants:
            if name_source in p.names.keys() and p.names[name_source] == name:
                return p
        else:
            raise KeyError(name)

    def bulk_add(self, participants: list[Participant], reservations: list[Reservation]):
        self.participants += participants
        self.reservations += reservations
        for reservation in reservations:
            reservation.connect()

    def remove_event(self, event: Event):
        self.events.remove(event)
        self.reservations = [r for r in self.reservations if r.event != event]

    def purge_participants(self):
        self.participants = [p for p in self.participants if len(p.reservations) > 0]


model = Model()

def load(data_store):
    global model
    try:
        model = data_store.load()
    except RuntimeError:
        print("unable to load json")
        model = Model()
        add_example_data()

    connect()

def add_example_data():
    model.sources = ["PM", "FL"]
    model.known_names = ["real", "FL"]
    e = Event(date="2025-01-01")
    model.events.append(e)
    p = Participant(names={"real": "Kurt", "FL": "somebody"})
    model.participants.append(p)
    model.participants.append(Participant(names={"real": "Max", "FL": "whatever"}))
    r = Reservation(event_uid=e.uid, participant_uid=p.uid, source="FL")
    model.reservations.append(r)

def connect():
    for reservation in model.reservations:
        reservation.event = model.event_by_uid(reservation.event_uid)
        reservation.participant = model.participant_by_uid(reservation.participant_uid)
        reservation.connect()
    for event in model.events:
        event.calculate_statistics()


def save(data_store):
    data_store.save(model.model_dump_json(indent=2))

statistics_colors = {
        "total": "blue",
        "expected": "blue",
        "shows": "green",
        "noshows": "#FFA0A0",
        "cancelled": "lightgrey",
        }

def event_statistics(event: Event):
    def make_element(icon, data_field):
        ui.button(icon=icon, color=statistics_colors[data_field]).bind_text(event.statistics, data_field).set_enabled(False)
        #ui.chip(icon=icon, color=color).bind_text(event.statistics, data_field)

    with ui.row():
        make_element("list", "expected")
        make_element("done", "shows")
        make_element("remove_circle_outline", "noshows")
        make_element("delete", "cancelled")

plus_minus_props = "size=s padding=0"


@ui.refreshable
def reservation_list(event: Event):
    with ui.grid(columns="2fr 100px 100px 100px 1fr 1fr").classes("gap-0 w-full"):
        ui.label("name") 
        ui.label("count")
        ui.label("shows")
        ui.label("medium")
        ui.label("event note")
        ui.label("participant note")
        for r in event.reservations:
            participant = r.participant
            ui.label(participant.all_names())
            with ui.row(wrap=False):
                ui.label().bind_text_from(r, "counter", backward=lambda c: c.count)
                with ui.button_group().props("rounded"):
                    ui.button(icon="add", on_click=r.add_one).props(plus_minus_props)
                    ui.button(icon="remove", on_click=r.cancel_one).bind_enabled_from(r, "counter", backward=Counter.can_cancel).props(plus_minus_props)
            with ui.row(wrap=False):
                ui.label().bind_text_from(r, "counter", backward=lambda c: c.showed)
                with ui.button_group().props("rounded"):
                    ui.button(icon="add", on_click=r.add_showed).bind_enabled_from(r, "counter", backward=Counter.can_add_showed).props(plus_minus_props)
                    ui.button(icon="remove", on_click=r.remove_showed).bind_enabled_from(r, "counter", backward=Counter.can_remove_showed).props(plus_minus_props)
            ui.label(r.source)
            ui.input().props("dense").bind_value(r, "note")
            ui.input().props("dense").bind_value(participant, "note")

def add_reservation(event: Event):
    with ui.row():
        event_participants = [r.participant for r in event.reservations]
        remaining_participants = [p for p in model.participants if not p in event_participants]
        options = {p.all_names(): p for p in remaining_participants}
        select = ui.select(options=list(options.keys()), with_input=True)
        source_select = ui.select(options=model.sources, value=model.sources[0])
        def add_participant():
            p = options[select.value]
            try:
                model.get_reservation(event=event, participant=p)
            except KeyError:
                r = Reservation.make(event=event, participant=p, source=source_select.value)
                model.reservations.append(r)
                event.calculate_statistics()
                reservation_list.refresh()
            else:
                ui.notify("participant already added", type="negative")

        ui.button("Add", on_click=add_participant)


def get_event_dates():
    dates_future = list(sorted((event.date for event in model.events if event.date + datetime.timedelta(days=2) > datetime.date.today())))
    dates_past = list(reversed(sorted((event.date for event in model.events if event.date + datetime.timedelta(days=2) <= datetime.date.today()))))
    return dates_future, dates_past

@contextmanager
def navbar(title: str):
    with ui.header().classes('items-center justify-between'):
        ui.label(title)

        with ui.row():
            yield
            ui.button(on_click=lambda: ui.navigate.to("/newevent"), icon='add')
            ui.button(on_click=lambda: ui.navigate.to("/participants"), icon='people')
            ui.button(on_click=lambda: ui.navigate.to("/settings"), icon='settings')
            ui.button(on_click=lambda: ui.navigate.to("/statistics"), icon='bar_chart')

            with ui.button(icon="event"):
                with ui.menu() as menu:
                    dates_future, dates_past = get_event_dates()
                    for date in dates_future:
                        ui.menu_item(date, lambda date=date: ui.navigate.to(f"/event/{date}"))
                    ui.separator()
                    for date in dates_past:
                        ui.menu_item(date, lambda date=date: ui.navigate.to(f"/event/{date}"))
    with ui.footer():
        v = version("muncher")
        ui.label(f"muncher {v}")

async def wait_confirm(message: str, ok_icon: str, ok_text: str):
    with ui.dialog() as dialog, ui.card():
        ui.label(message)
        with ui.row():
            ui.button(ok_text, icon=ok_icon, color="green", on_click=lambda: dialog.submit(True))
            ui.button("Cancel", icon="cancel", color="red", on_click=lambda: dialog.submit(False))


    result = await dialog
    dialog.clear()
    return result


def edit_event_dialog(event: Event):
    with ui.dialog() as edit_dialog, ui.card():
        date_element = ui.date(value=event.date.isoformat())
        def save_event():
            event.date = datetime.date.fromisoformat(date_element.value)
            edit_dialog.close()
            ui.navigate.to(f"/event/{event.date.isoformat()}")
        async def delete():
            really_delete = await wait_confirm(f"Do you really want to delete the event at {event.date}?", ok_icon="delete", ok_text="Delete")
            if really_delete:
                model.remove_event(event)
                ui.navigate.to("/")
            edit_dialog.close()
        with ui.row():
            ui.button("save", icon="save", color="positive", on_click=save_event)
            ui.button("cancel", icon="cancel", on_click=edit_dialog.close)
            ui.button("delete", icon="delete", color="warning", on_click=delete)
    return edit_dialog

@ui.page("/event/{date}")
def event_page(date: str):
    try:
        event = model.event_by_date(date)
    except KeyError:
        ui.label("no event on this date")
    else:
        edit_dialog = edit_event_dialog(event)
        with navbar(date):
            ui.button(icon="edit", on_click=edit_dialog.open)
        event_statistics(event)
        reservation_list(event)
        add_reservation(event)
        bulk_import_button(event)


@ui.page("/newevent")
def newevent():
    with navbar("new event"):
        pass
    date = ui.date()
    def create():
        d = date.value
        try:
            model.event_by_date(d)
            ui.notify("date already has an event", type="negative")
        except KeyError:
            e = Event(date=d)
            model.events.append(e)
            for p in model.participants:
                if p.add_default:
                    model.reservations.append(Reservation.make(event=e, participant=p, source="auto"))
            ui.navigate.to(f"/event/{d}")
    ui.button("Add", on_click=create)

@ui.refreshable
def participant_list():
    for p in model.participants:
        for name in model.known_names:
            ui.input(name).bind_value(p.names, name)
        ui.checkbox("add").bind_value(p, "add_default")
        ui.label(str(len(p.reservations)))
        ui.input("note").bind_value(p, "note")


def add_participant():
    name_inputs = {}
    for name in model.known_names:
        name_inputs[name] = ui.input(name)
    def save_participant():
        names = {k: v.value for k, v in name_inputs.items()}
        if len([n for n in names.values() if n]) == 0:
            ui.notify("fill out at least one name", type="negative")
        else:
            p = Participant(names=names)
            model.participants.append(p)
            for v in name_inputs.values():
                v.value = ""
            participant_list.refresh()
    ui.button("add", on_click=save_participant)
    ui.label("")

class ImportFailed(RuntimeError):
    pass

def import_auto(data):
    raise ImportFailed("automatic import not implemented yet")


async def import_fl(data: str, event: Event):
    new_participants = []
    new_reservations = []
    import_names = []
    buffer = io.StringIO(data)
    reader = csv.DictReader(buffer)

    with ui.dialog() as confirm_dialog, ui.card():
        with ui.grid(columns=3):
            ui.label("name")
            ui.icon("people")
            ui.icon("event")

            for row in reader:
                if row["Status"] not in ("Going", "Interested"):
                    continue
                name = row["Nickname"]
                ui.label(name)
                try:
                    p = model.get_participant_by_name(name, name_source="FL")
                    ui.icon("check", color="grey")
                except KeyError:
                    p = Participant(names={"FL": name})
                    new_participants.append(p)
                    ui.icon("add_circle", color="green")

                try:
                    r = model.get_reservation(event=event, participant=p)
                    ui.icon("check", color="grey")
                except KeyError:
                    r = Reservation(event=event, participant=p, event_uid=event.uid, participant_uid=p.uid, source="FL-import")
                    new_reservations.append(r)
                    ui.icon("add_circle", color="green")
                    if row["Status"] != "Going":
                        if r.counter.can_cancel():
                            r.cancel_one()
                        if not r.note:
                            r.note = "maybe"
        with ui.row():
            ui.button("Import", icon="check", color="green", on_click=lambda: confirm_dialog.submit(True))
            ui.button("Cancel", icon="cancel", color="red", on_click=lambda: confirm_dialog.submit(False))

    confirmed = await confirm_dialog
    if confirmed:
        model.bulk_add(new_participants, new_reservations)
        ui.navigate.reload()
        ui.notify("Imported")
    else:
        ui.notify("Import canceled", type="negative")
    confirm_dialog.clear()


import_tools = {
        #"auto": import_auto,
        "FL": import_fl,
        }

def bulk_import_button(event: Event):
    with ui.dialog() as dialog, ui.card():
        ui.label("Import")
        with ui.row():
            for name, f in import_tools.items():
                async def func():
                    try:
                        await f(textarea.value, event)
                    except ImportFailed as e:
                        ui.notify(f"Import failed: {e}", type="negative")
                    dialog.close()
                ui.button(f"import ({name})", icon="file_upload", on_click=func)
            ui.button("Cancel", icon="cancel", on_click=dialog.close)
        textarea = ui.textarea(label="import text")
    ui.button("import", icon="file_upload", on_click=dialog.open)

def purge_participant_button():
    async def purge():
        really_purge = await wait_confirm("Do you really want to purge the participant list?", ok_text="purge", ok_icon="delete")
        if really_purge:
            model.purge_participants()
            participant_list.refresh()
    ui.button("purge participants with no events", icon="delete", color="warning", on_click=purge)


def auto_clean_action():
    if model.auto_remove_events:
        events_to_remove = [event for event in model.events if (datetime.date.today()-event.date).days > model.auto_remove_events_after_days]
        for event in events_to_remove:
            model.remove_event(event)
    if model.auto_purge_participants:
        model.purge_participants()


@ui.page("/participants")
def participants():
    with navbar("participant list"):
        pass
    with ui.grid(columns=3+len(model.known_names)):
        for name in model.known_names:
            ui.label(name)
        ui.label("add default")
        ui.label("num events")
        ui.label("note")

        participant_list()
        add_participant()
    purge_participant_button()

async def restore_backup(event):
    data = await event.file.text()
    global model
    try:
        new_model = Model.model_validate_json(data)
    except RuntimeError as e:
        ui.notify(f"Restoring backup failed: {e}", type="negative")
    else:
        model = new_model
        connect()
        ui.notify("backup restored")
        ui.navigate.to("/")

@ui.page("/settings")
def settings():
    with navbar("settings"):
        pass

    with ui.row():
        name_fields = ui.input("name fields", value=",".join(model.known_names))
        def apply_name_fields():
            model.known_names = name_fields.value.split(",")
        ui.button("update", icon="save", on_click=apply_name_fields)

    with ui.row():
        sources = ui.input("reservation sources", value=",".join(model.sources))
        def apply_sources():
            model.sources = sources.value.split(",")
        ui.button("update", icon="save", on_click=apply_sources)

    ui.separator()

    ui.checkbox("auto-purge participants when they have no reservations").bind_value(model, "auto_purge_participants")
    ui.checkbox("auto-remove events after some time").bind_value(model, "auto_remove_events")
    ui.number("auto remove after N days", min=1, precision=0).bind_value(model, "auto_remove_events_after_days").bind_enabled(model, "auto_remove_events")
    ui.button("perform auto clean now", icon="delete_sweep", on_click=auto_clean_action)

    ui.separator()

    with ui.row():
        ui.button("download backup", icon="download", on_click=lambda: ui.download("/backup"))
        ui.upload(on_upload=restore_backup, label="restore backup", multiple=False, max_files=1)

@ui.page("/statistics")
def statistics():
    with navbar("statistics"):
        pass
    fields = ("total", "shows", "noshows", "cancelled")
    with ui.grid(columns=1+len(fields)):
        ui.label("date")
        for f in fields:
            ui.label(f)

        _, past_events = get_event_dates()
        data = {f: [] for f in fields}
        for event_date in past_events:
            event = model.event_by_date(event_date)
            ui.label(event_date)
            for f in fields:
                ui.label(event.statistics[f])
                data[f].append(event.statistics[f])


    ui.echart({
        "xAxis": {"type": "category", "data": past_events},
        "yAxis": {
            "type": "value"
            },
        "series": [
            {"type": "bar", "stack": "" if f=="total" else "Ad", "name": f, "data": data[f], "color": statistics_colors[f]}
            for f in fields if f!= "total"],
        "legend": {}
        })
    
@app.get("/backup")
def backup():
    dump = model.model_dump()
    print(dump)
    return dump


@ui.page("/")
def index():
    future_events, _ = get_event_dates()
    if len(future_events) > 0:
        ui.navigate.to(f"/event/{future_events[0]}")
    else:
        with navbar("homepage"):
            pass
        ui.label("no future events planned")

def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", type=str, default=None)
    parser.add_argument("--folder", type=str, default="data", required=False)
    return parser.parse_args()


def main():
    args = parse_args()
    data_store = BackupSave(folder=args.folder, basename="data.json", validator=Model.model_validate_json)
    load(data_store)
    app.on_startup(lambda: startup_actions(data_store))
    app.on_shutdown(lambda: save(data_store))
    ui.run(host=args.host, title="muncher", reload=False)

def startup_actions(data_store):
    app.timer(10.0, lambda: save(data_store))
    app.timer(24*3600.0, auto_clean_action)

if __name__ == '__main__':
    main()

