from app.services.stocks import is_tokenized_stock, learn_stock_addresses, name_is_stock


def test_named_stock_tokens_are_detected():
    assert name_is_stock("NVIDIA • Robinhood Token")
    assert name_is_stock("SpaceX - Backpack Securities")
    assert name_is_stock("Tesla xStock") and name_is_stock("Apple Tokenized Equity")
    assert not name_is_stock("GME Chain") and not name_is_stock("Pepe the Frog")


def test_ticker_only_rows_use_learned_addresses_and_robinhood_list():
    assert is_tokenized_stock("robinhood", "NVDA", None, "0xabc")
    assert not is_tokenized_stock("sol", "NVDA", None, "SoMeMint")  # ticker alone is not trusted off Robinhood
    assert is_tokenized_stock("sol", "XYZ", None, "AbCmint", known_addresses={"abcmint"})
    assert is_tokenized_stock("base", "FOO", None, "0x1", extra_symbols={"foo"})


def test_a_named_memecoin_with_a_stock_ticker_is_kept():
    assert not is_tokenized_stock("robinhood", "GME", "GameStop Memecoin", "0x2")
    assert is_tokenized_stock("robinhood", "GME", "GameStop • Robinhood Token", "0x3")


def test_learning_from_rows():
    rows = [{"address": "0xAA", "name": "Meta • Robinhood Token"}, {"address": "0xBB", "name": "Pepe"}]
    assert learn_stock_addresses(rows) == {"0xaa"}
