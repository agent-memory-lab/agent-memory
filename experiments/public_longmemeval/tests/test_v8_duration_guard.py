from fractions import Fraction
import pytest
from experiments.public_longmemeval.v8_duration_guard import duration, decide

@pytest.mark.parametrize("s,expected",[
    ("1 hour 15 minutes",4500),("an hour and fifteen minutes",4500),
    ("Two and a half hours.",9000),("an hour and a half.",5400),
    ("half an hour",1800),("a quarter of an hour",900),
    ("one and three quarters hours",6300),("2.25 hours",8100),
    ("ninety minutes",5400),("twenty-one seconds",21),
    ("one week and two days",777600),("2 hrs and 15 mins",8100),
    ("0 seconds",0),("0.125 seconds",Fraction(1,8)),
    ("one hour and thirty minutes and five seconds",5405),
    ("three quarters of an hour",2700),
])
def test_exact(s,expected):
    assert duration(s)==expected

@pytest.mark.parametrize("s",[
    "about 2 hours","2 to 3 hours","2 hours or 3 hours","not 2 hours",
    "2 hours except weekends","2 hours?","2 months","1 year",
    "-2 hours","2 hours, approximately","1 hour and 2 hours",
    "30 minutes and 1 hour","2 h","2 hours plus 3 minutes",
    "2 hours and a half or so","2 hours and","The wait was 2 hours",
    "2 days before Monday","1 hour 2 months","2 hours and 3",
    "two and a half and a quarter hours","2.5. hours","2:30",
    "an of an hour","1.5 hours and a half",
])
def test_fallthrough(s):
    assert duration(s) is None

@pytest.mark.parametrize("ref,pred,verdict",[
    ("135 minutes","two hours and a quarter","correct"),
    ("135 minutes","two hours and a half","incorrect"),
    ("3 days","72 hours","correct"),
    ("3 days","72 minutes","incorrect"),
    ("45 minutes","three quarters of an hour","correct"),
    ("45 minutes","half an hour","incorrect"),
    ("1.5 hours","ninety minutes","correct"),
    ("1.5 hours","an hour and forty minutes","incorrect"),
    ("2 weeks","14 days","correct"),
    ("2 weeks","13 days","incorrect"),
    ("1 hour","about 1 hour",None),
    ("30 days","1 month",None),
])
def test_new_duration_pairs(ref,pred,verdict):
    assert decide("How long did it last?",ref,pred,"temporal-reasoning",False)==verdict

def test_category_and_question_guard():
    assert decide("What time?", "2 hours","120 minutes","temporal-reasoning",False) is None
    assert decide("How long?", "2 hours","120 minutes","knowledge-update",False) is None
    assert decide("How long?", "2 hours","120 minutes","temporal-reasoning",True) is None
