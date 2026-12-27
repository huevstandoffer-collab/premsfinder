from aiogram.fsm.state import State, StatesGroup


class ScanStates(StatesGroup):
    waiting_group = State()
    confirming = State()
