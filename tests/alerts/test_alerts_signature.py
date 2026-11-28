"""Known vectors and malformed-header checks for webhook signatures."""

import inspect

from alertsapp import signature
from alertsapp.signature import verify_signature


def test_signature_vectors_and_malformed_headers():
    short_body = b'{"a":1}'
    valid_short = (
        "sha256=1c76fbb930d3aa8b1633728fae212c68ca68a6752bb319b98be6fe17e86cf5b8"
    )
    assert verify_signature("0123456789abcdef", short_body, valid_short)

    long_body = (
        b'{"subscription_id":"sub_01M8H6XQ2T7V9B3D5F1G4H8J0K","delivery_id":"'
        b'dlv_01M8H7K0Z5R3Q8W2N6B4C9D7F1","event":{"id":"evt_01M8H7JTE0XESK79KPSFVY8Q4V",'
        b'"type":"airport_disruption","domain":"air","time":{"start":"2026-11-28T13:10:00Z",'
        b'"end":"2026-11-28T14:00:00Z","detected_at":"2026-11-28T14:05:12Z"},'
        b'"location":{"h3":"871f05818ffffff","point":[12.656,55.6179],"geometry":null},'
        b'"subject":{"kind":"airfield","icao24":null,"registration":null,"callsign":null,'
        b'"type_code":null,"operator":null,"airfield":"EKCH"},"score":0.87,"confidence":0.6,'
        b'"baseline":{"metric":"holds_per_hour","observed":14.0,"expected":1.2,"ratio":11.67,'
        b'"window_days":90},"summary":"14 aircraft holding at EKCH, 11.7x the 90-day norm",'
        b'"evidence":[{"id":"ev1","kind":"track","uri":"evidence:sha256/'
        b'3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2.geojson",'
        b'"sha256":"3f59bae0d4c8beadab0d8b72f213e7d2be6751c8d38b4617b36f514bc58032d2",'
        b'"source":"adsb.lol","captured_at":"2026-11-28T14:04:50Z"}],"provenance":'
        b'{"detector":"airport_disruption@0.1","run_id":"live-20261128T1405","sources":'
        b'[{"name":"adsb.lol","license":"ODbL","retrieved_at":"2026-11-28T14:04:50Z"}]},'
        b'"related":[]}}'
    )
    assert len(long_body) == 1150
    long_signature = (
        "sha256=304d1206aa6b7ff45d3558b716140eae702f9aaa7da71ccc5a1d36fa3923b15d"
    )
    secret = "s3cr3t-demo-secret-0123456789"
    assert verify_signature(secret, long_body, long_signature)
    assert not verify_signature(secret, long_body[:-1] + b"x", long_signature)
    assert not verify_signature(secret, long_body, long_signature.upper())
    assert not verify_signature(secret, long_body, long_signature.removeprefix("sha256="))
    assert not verify_signature(secret, long_body, None)
    assert not verify_signature(secret, long_body, "")
    assert not verify_signature(secret, long_body, "sha256=é")
    assert "compare_digest" in inspect.getsource(signature.verify_signature)
