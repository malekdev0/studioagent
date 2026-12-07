"""ISO 3166-1 alpha-2 country catalog.

Used to validate configured discovery countries and to show readable names in
the dashboard. Discovery itself is performed by the source adapters, which use
the ISO code to select an OpenStreetMap area.
"""

from __future__ import annotations

# The catalog is written as one comma separated block for compactness.
_COUNTRY_BLOCK = """
AF:Afghanistan,AX:Aland Islands,AL:Albania,DZ:Algeria,AS:American Samoa,AD:Andorra,AO:Angola,AI:Anguilla,AQ:Antarctica,AG:Antigua and Barbuda,AR:Argentina,AM:Armenia,AW:Aruba,AU:Australia,AT:Austria,AZ:Azerbaijan,
BS:Bahamas,BH:Bahrain,BD:Bangladesh,BB:Barbados,BY:Belarus,BE:Belgium,BZ:Belize,BJ:Benin,BM:Bermuda,BT:Bhutan,BO:Bolivia,BQ:Bonaire and Sint Eustatius,BA:Bosnia and Herzegovina,BW:Botswana,BV:Bouvet Island,BR:Brazil,IO:British Indian Ocean Territory,BN:Brunei,BG:Bulgaria,BF:Burkina Faso,BI:Burundi,
CV:Cabo Verde,KH:Cambodia,CM:Cameroon,CA:Canada,KY:Cayman Islands,CF:Central African Republic,TD:Chad,CL:Chile,CN:China,CX:Christmas Island,CC:Cocos Islands,CO:Colombia,KM:Comoros,CG:Congo,CK:Cook Islands,CR:Costa Rica,CI:Cote d'Ivoire,HR:Croatia,CU:Cuba,CW:Curacao,CY:Cyprus,CZ:Czechia,
DK:Denmark,DJ:Djibouti,DM:Dominica,DO:Dominican Republic,
EC:Ecuador,EG:Egypt,SV:El Salvador,GQ:Equatorial Guinea,ER:Eritrea,EE:Estonia,SZ:Eswatini,ET:Ethiopia,
FK:Falkland Islands,FO:Faroe Islands,FJ:Fiji,FI:Finland,FR:France,GF:French Guiana,PF:French Polynesia,TF:French Southern Territories,
GA:Gabon,GM:Gambia,GE:Georgia,DE:Germany,GH:Ghana,GI:Gibraltar,GR:Greece,GL:Greenland,GD:Grenada,GP:Guadeloupe,GU:Guam,GT:Guatemala,GG:Guernsey,GN:Guinea,GW:Guinea-Bissau,GY:Guyana,
HT:Haiti,HM:Heard Island and McDonald Islands,VA:Holy See,HN:Honduras,HK:Hong Kong,HU:Hungary,
IS:Iceland,IN:India,ID:Indonesia,IR:Iran,IQ:Iraq,IE:Ireland,IM:Isle of Man,IL:Israel,IT:Italy,
JM:Jamaica,JP:Japan,JE:Jersey,JO:Jordan,
KZ:Kazakhstan,KE:Kenya,KI:Kiribati,KP:North Korea,KR:South Korea,KW:Kuwait,KG:Kyrgyzstan,
LA:Laos,LV:Latvia,LB:Lebanon,LS:Lesotho,LR:Liberia,LY:Libya,LI:Liechtenstein,LT:Lithuania,LU:Luxembourg,
MO:Macao,MG:Madagascar,MW:Malawi,MY:Malaysia,MV:Maldives,ML:Mali,MT:Malta,MH:Marshall Islands,MQ:Martinique,MR:Mauritania,MU:Mauritius,YT:Mayotte,MX:Mexico,FM:Micronesia,MD:Moldova,MC:Monaco,MN:Mongolia,ME:Montenegro,MS:Montserrat,MA:Morocco,MZ:Mozambique,MM:Myanmar,
NA:Namibia,NR:Nauru,NP:Nepal,NL:Netherlands,NC:New Caledonia,NZ:New Zealand,NI:Nicaragua,NE:Niger,NG:Nigeria,NU:Niue,NF:Norfolk Island,MK:North Macedonia,MP:Northern Mariana Islands,NO:Norway,
OM:Oman,
PK:Pakistan,PW:Palau,PS:Palestine,PA:Panama,PG:Papua New Guinea,PY:Paraguay,PE:Peru,PH:Philippines,PN:Pitcairn,PL:Poland,PT:Portugal,PR:Puerto Rico,
QA:Qatar,
RE:Reunion,RO:Romania,RU:Russia,RW:Rwanda,
BL:Saint Barthelemy,SH:Saint Helena,KN:Saint Kitts and Nevis,LC:Saint Lucia,MF:Saint Martin,PM:Saint Pierre and Miquelon,VC:Saint Vincent and the Grenadines,WS:Samoa,SM:San Marino,ST:Sao Tome and Principe,SA:Saudi Arabia,SN:Senegal,RS:Serbia,SC:Seychelles,SL:Sierra Leone,SG:Singapore,SX:Sint Maarten,SK:Slovakia,SI:Slovenia,SB:Solomon Islands,SO:Somalia,ZA:South Africa,GS:South Georgia,SS:South Sudan,ES:Spain,LK:Sri Lanka,SD:Sudan,SR:Suriname,SJ:Svalbard,SE:Sweden,CH:Switzerland,SY:Syria,
TW:Taiwan,TJ:Tajikistan,TZ:Tanzania,TH:Thailand,TL:Timor-Leste,TG:Togo,TK:Tokelau,TO:Tonga,TT:Trinidad and Tobago,TN:Tunisia,TR:Turkiye,TM:Turkmenistan,TC:Turks and Caicos Islands,TV:Tuvalu,
UG:Uganda,UA:Ukraine,AE:United Arab Emirates,GB:United Kingdom,US:United States,UM:United States Minor Outlying Islands,UY:Uruguay,UZ:Uzbekistan,
VU:Vanuatu,VE:Venezuela,VN:Viet Nam,VG:Virgin Islands British,VI:Virgin Islands US,
WF:Wallis and Futuna,EH:Western Sahara,YE:Yemen,ZM:Zambia,ZW:Zimbabwe
"""

COUNTRIES: dict[str, str] = {
    part.split(":", 1)[0]: part.split(":", 1)[1]
    for part in (chunk.strip() for chunk in _COUNTRY_BLOCK.replace("\n", "").split(","))
    if part and ":" in part
}

# Default discovery set: a broad global spread rather than one continent. Users
# can change this from Autopilot → Settings at any time.
DEFAULT_COUNTRIES: tuple[str, ...] = (
    "US",
    "GB",
    "DE",
    "FR",
    "NL",
    "ES",
    "IT",
    "PT",
    "PL",
    "SE",
    "IE",
    "BE",
    "AT",
    "CH",
    "CA",
    "BR",
    "MX",
    "AR",
    "IN",
    "AU",
    "NZ",
    "JP",
    "SG",
    "ZA",
    "NG",
    "KE",
    "AE",
    "TR",
)


def country_name(code: str | None) -> str:
    """Return a readable country name for an ISO alpha-2 code."""
    if not code:
        return "Unknown"
    return COUNTRIES.get(code.upper(), code.upper())
