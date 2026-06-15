from pysaeco.avanti import (
    AVANTI_RECIPES,
    AmericanCoffee,
    AvantiCommand,
    AvantiCommandError,
    AvantiFrame,
    AvantiPinError,
    AvantiResponse,
    AvantiResponseCrcError,
    Cappuccino,
    Coffee,
    Espresso,
    ResponseAssembler,
    amount_ml_to_scalar,
    build_command_packet,
    parse_recipe_expression,
    parse_response_frame,
    raise_for_response_errors,
    show_pin_packet,
)


def test_builds_show_pin_packet() -> None:
    assert show_pin_packet().hex(" ") == "fe ff 0f 00 03 12 34 18 bb f7"


def test_parses_response_frame() -> None:
    frame = build_command_packet(AvantiCommand.SHOW_PIN)
    parsed = parse_response_frame(frame)

    assert parsed is not None
    assert parsed.response == 0x12
    assert parsed.payload == b"\x34\x18"
    assert parsed.crc_ok is True


def test_response_assembler_combines_split_frames() -> None:
    frame = build_command_packet(AvantiCommand.ENTER_STANDBY)
    assembler = ResponseAssembler()

    assert assembler.feed(frame[:4]) == []
    assert assembler.feed(frame[4:]) == [frame]


def test_raise_for_response_errors_rejects_crc_mismatch() -> None:
    frame = AvantiFrame(response=AvantiResponse.READ_STATUS, payload=b"", crc_ok=False)

    try:
        raise_for_response_errors([frame])
    except AvantiResponseCrcError as exc:
        assert exc.frame is frame
    else:
        raise AssertionError("expected response CRC validation")


def test_raise_for_response_errors_maps_machine_error_frames() -> None:
    for response, error_type in [
        (AvantiResponse.CMD_ERROR, AvantiCommandError),
        (AvantiResponse.PIN_ERROR, AvantiPinError),
    ]:
        frame = AvantiFrame(response=response, payload=b"\x01", crc_ok=True)

        try:
            raise_for_response_errors([frame])
        except error_type as exc:
            assert exc.frame is frame
        else:
            raise AssertionError(f"expected {error_type.__name__}")


def test_recipe_payload_matches_reversed_script_shape() -> None:
    recipe = Espresso(coffee_ml=50, aroma=3, prebrew=1, temperature=2)

    assert recipe.payload().hex(" ") == "01 03 01 32 02 00 7b 00"


def test_builtin_recipes_include_initial_home_assistant_buttons() -> None:
    assert [recipe.name for recipe in AVANTI_RECIPES] == [
        "Espresso",
        "Coffee",
        "American Coffee",
        "Cappuccino",
    ]
    assert [recipe.payload().hex(" ") for recipe in AVANTI_RECIPES] == [
        "01 05 01 32 01 00 7b 00",
        "03 03 01 39 01 00 7b 00",
        "04 03 01 1d 01 00 7b 00",
        "0a 05 01 1d 01 13 7b 00",
    ]


def test_recipes_accept_human_ml_amounts() -> None:
    assert Coffee(coffee_ml=105).payload().hex(" ") == "03 03 01 32 01 00 7b 00"
    assert AmericanCoffee(coffee_ml=200).payload().hex(" ") == "04 03 01 2b 01 00 7b 00"
    assert Cappuccino(coffee_ml=90, milk_ml=100).payload().hex(" ") == (
        "0a 05 01 2b 01 26 7b 00"
    )


def test_amount_ml_to_scalar_rounds_to_machine_step() -> None:
    assert amount_ml_to_scalar(110, 70, 140, "coffee") == 57
    assert amount_ml_to_scalar(112, 70, 140, "coffee") == 57
    assert amount_ml_to_scalar(113, 70, 140, "coffee") == 64


def test_amount_ml_to_scalar_rejects_out_of_range_values() -> None:

    try:
        amount_ml_to_scalar(65, 70, 140, "coffee")
    except ValueError as exc:
        assert str(exc) == "coffee amount must be between 70ml and 140ml"
    else:
        raise AssertionError("expected range validation")


def test_parse_recipe_expression_accepts_known_recipe_calls() -> None:
    recipe = parse_recipe_expression("Cappuccino(coffee_ml=90, milk_ml=100)")

    assert isinstance(recipe, Cappuccino)
    assert recipe.payload().hex(" ") == "0a 05 01 2b 01 26 7b 00"


def test_parse_recipe_expression_rejects_unknown_or_unsafe_expressions() -> None:
    for expression in ["Latte()", "__import__('os')", "Espresso(50)", "Espresso(coffee_ml='50')"]:
        try:
            parse_recipe_expression(expression)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected {expression!r} to be rejected")
