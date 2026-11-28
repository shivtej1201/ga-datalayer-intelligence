import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.correlation import compare_events

def test_match_and_parameter_diff():
 dl={"event_name":"purchase","payload":{"event":"purchase","value":100,"currency":"INR","ecommerce":{"items":[{"item_id":"123"}]}}}
 ga={"event_name":"purchase","params":{"en":"purchase","ep.value":"100","ep.currency":"INR","ep.item_id":"123"}}
 status,confidence,reason,diff=compare_events(dl,ga)
 assert status in {"MATCHED","PARAMETER_MISMATCH"}
 assert confidence>0
 assert "currency" in diff["common"]

def test_unmatched():
 a,b,c,d=compare_events({"event_name":"add_to_cart","payload":{"event":"add_to_cart"}},{"event_name":"purchase","params":{}})
 assert a=="UNMATCHED" and b==0
