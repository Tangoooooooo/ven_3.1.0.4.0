/**
 * Cloudflare Worker multiutente per il monitor idrico.
 * D1 binding: DB. Secrets: TELEGRAM_TOKEN, WEBHOOK_SECRET, SYNC_SECRET.
 * Vars: ADMIN_TELEGRAM_IDS (comma-separated; default iniziale documentato).
 * Riutilizza bot_data(key, value, updated_at); non modifica il webhook da solo.
 */
const INITIAL_ADMIN_ID = "947324755";
const USER_PREF_KEYS = new Set(["filtri", "monitor_nessuna", "soglie_manuali", "portal_bacini", "pending_cmd", "pending_staz", "last_update_id"]);
const DEFAULT_PREFS = { filtri: [], monitor_nessuna: false, soglie_manuali: {}, portal_bacini: [], pending_cmd: "", pending_staz: "", last_update_id: 0 };
const PORTAL_BASINS = [{ id: 5, name: "ADIGE" }, { id: 6, name: "BRENTA" }, { id: 9, name: "LEMENE" }, { id: 3, name: "LIVENZA" }, { id: 4, name: "PIAVE" }, { id: 8, name: "TAGLIAMENTO" }];

const REGION_META = {
  VEN: { label: "Protezione civile Regione del Veneto" },
  FVG: { label: "Protezione civile Regione Autonoma Friuli Venezia Giulia" }
};

const CAT_ORDER = ["FIUMI", "LAGHI", "MARE", "NON OPERATIVE"];
const SHEET_CSV_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vSlOVOLzykc2XlmGtR54MGdHNzfiXN6njZJHxI0AGdsrnYbvbKCv--jrCyZ6Kn77g7cOfx_bGLYtPJd/pub?gid=0&single=true&output=csv";
let stationNameOverridesCache = { expiresAt: 0, names: {} };

const MENU_TREE = {
  VEN: {
    FIUMI: [
      { c: "ADIGE", s: [
        { n: "Adige a Albaredo", ids: ["VEN_270", "VEN_300001640"] },
        { n: "Adige a Badia Polesine", ids: ["VEN_281", "VEN_300001720"] },
        { n: "Adige a Boara Pisani", ids: ["VEN_300001723"] },
        { n: "Adige a Borghetto (TN)", ids: ["VEN_300001860"] },
        { n: "Adige a Bronzolo (BZ)", ids: ["VEN_300004400"] },
        { n: "Adige a Cavarzere", ids: ["VEN_293", "VEN_300001732"] },
        { n: "Adige a Legnago", ids: ["VEN_301", "VEN_300001740"] },
        { n: "Adige a Marco (TN)", ids: ["VEN_300001810"] },
        { n: "Adige a Pescantina", ids: ["VEN_607", "VEN_300005680"] },
        { n: "Adige a Trento (TN)", ids: ["VEN_300001809"] },
        { n: "Adige a Verona", ids: ["VEN_332", "VEN_300001786"] },
        { n: "Adige a Vo' Destro (TN)", ids: ["VEN_300001811"] },
        { n: "Adige a Ponte S.Pancrazio", ids: ["DAO_10367"] }
      ]},
      { c: "AGNO", s: [
        { n: "Agno a Ponte Brogliano", ids: ["VEN_300001768"] },
        { n: "Agno a Recoaro Terme", ids: ["VEN_300001701"] },
        { n: "Agno a Cornedo Vicentino", ids: ["DAO_1164"] }
      ]},
      { c: "ALPONE", s: [
        { n: "Alpone a Monteforte", ids: ["VEN_273", "VEN_300001662"] },
        { n: "Alpone a S.Bonifacio", ids: ["VEN_322", "VEN_300001775"] },
        { n: "Alpone a Montecchia di Crosara", ids: ["DAO_10162"] }
      ]},
      { c: "ANSIEI", s: [{ n: "Ansiei a Ponte Malon", ids: ["VEN_680", "VEN_300007020"] }] },
      { c: "ARDO", s: [{ n: "Ardo a Fisterre (Belluno)", ids: ["VEN_648", "VEN_300006461"] }] },
      { c: "ASTICO", s: [
        { n: "Astico a Lugo di Vicenza", ids: ["VEN_300001744"] },
        { n: "Astico a Pedescala", ids: ["VEN_300002042"] }
      ]},
      { c: "AVENALE", s: [{ n: "Avenale a Castelfranco Veneto", ids: ["VEN_653", "VEN_300006480"] }] },
      { c: "BACCHIGLIONE", s: [
        { n: "Bacchiglione a Bovolenta", ids: ["VEN_287", "VEN_300001726"] },
        { n: "Bacchiglione a Longare", ids: ["VEN_303", "VEN_300001742"] },
        { n: "Bacchiglione a Montegalda", ids: ["VEN_308", "VEN_300001761"] },
        { n: "Bacchiglione a Padova Voltabarozzo", ids: ["VEN_334", "VEN_300001788"] },
        { n: "Bacchiglione a Ponte Marchese", ids: ["VEN_276", "VEN_300001681"] },
        { n: "Bacchiglione a Ponte San Nicolo'", ids: ["VEN_595", "VEN_300004280"] },
        { n: "Bacchiglione a Vicenza", ids: ["VEN_333", "VEN_300001787"] },
        { n: "Bacchiglione a Ponte 4 Martiri", ids: ["DAO_1217"] },
        { n: "Bacchiglione a Pontelongo", ids: ["DAO_10224"] }
      ]},
      { c: "BIOIS", s: [
        { n: "Biois a Cencenighe", ids: ["VEN_300002040"] },
        { n: "Biois a Vallada", ids: ["VEN_597", "VEN_300004380"] }
      ]},
      { c: "BISATTO", s: [{ n: "Bisatto a Vo' Vecchio", ids: ["VEN_408", "VEN_300002100"] }] },
      { c: "BOITE", s: [
        { n: "Boite a Cancia", ids: ["VEN_403", "VEN_300002041"] },
        { n: "Boite a Podestagno", ids: ["VEN_214", "VEN_300000248"] },
        { n: "Boite a Socol (Cortina)", ids: ["VEN_682", "VEN_300007022"] }
      ]},
      { c: "BRENDOLA", s: [{ n: "Brendola a Sarego", ids: ["VEN_637"] }] },
      { c: "BRENTA", s: [
        { n: "Brenta a Barzizza", ids: ["VEN_283", "VEN_300001722"] },
        { n: "Brenta a Borgo Valsugana (TN)", ids: ["VEN_300001863"] },
        { n: "Brenta a Enego", ids: ["VEN_374", "VEN_300001880"] },
        { n: "Brenta a Levico Ponte Cervia (TN)", ids: ["VEN_300004200"] },
        { n: "Brenta a Limena", ids: ["VEN_302", "VEN_300001741"] },
        { n: "Brenta a Ospedaletto (TN)", ids: ["VEN_300004221"] },
        { n: "Brenta a Ponte Filippini (TN)", ids: ["VEN_300001861"] },
        { n: "Brenta a Ponte Zaccon (TN)", ids: ["VEN_300004223"] },
        { n: "Brenta a Pontevigodarzere", ids: ["VEN_629", "VEN_300006140"] },
        { n: "Brenta a Stra", ids: ["VEN_329", "VEN_300001783"] },
        { n: "Brenta a Vigonovo", ids: ["VEN_646", "VEN_300006440"] },
        { n: "Brenta a Campo San Martino", ids: ["DAO_1154"] },
        { n: "Brenta a Corte", ids: ["DAO_1218"] }
      ]},
      { c: "CAGNOLA", s: [{ n: "Cagnola a Bovolenta", ids: ["VEN_678", "VEN_300006980"] }] },
      { c: "CANAL BIANCO", s: [
        { n: "Canal Bianco a Ca' Moro Dona'", ids: ["VEN_665", "VEN_300006900"] },
        { n: "Canal Bianco a Fenil del Turco", ids: ["VEN_666", "VEN_300006920"] },
        { n: "Canal Bianco a Zelo", ids: ["VEN_693", "VEN_300007240"] },
        { n: "Canal Bianco ad Adria", ids: ["VEN_664", "VEN_300006880"] }
      ]},
      { c: "CANALE MORTO", s: [{ n: "D2P - Canale Morto", ids: ["VEN_300004443"] }] },
      { c: "CAORAME", s: [{ n: "Caorame a Pont (Feltre)", ids: ["VEN_683", "VEN_300007023"] }] },
      { c: "CHIAMPO", s: [
        { n: "Chiampo a Chiampo", ids: ["VEN_679", "VEN_300007000"] },
        { n: "Chiampo a S.Vito Veronese", ids: ["VEN_377", "VEN_300001921"] },
        { n: "Chiampo ad Arzignano", ids: ["DAO_10157"] },
        { n: "Chiampo - Via XXIV Maggio", ids: ["DAO_10163"] },
        { n: "Chiampo ad Altissimo", ids: ["DAO_10173"] }
      ]},
      { c: "CISMON", s: [
        { n: "Cismon a Fiera di Primiero (TN)", ids: ["VEN_300002221"] },
        { n: "Cismon a San Martino di Castrozza (TN)", ids: ["VEN_300004260"] },
        { n: "Cismon a Fonzaso", ids: ["DAO_1155"] },
        { n: "Cismon a Cismon del Grappa", ids: ["DAO_1167"] }
      ]},
      { c: "COLMEDA", s: [{ n: "Colmeda a Pedavena", ids: ["VEN_647", "VEN_300006460"] }] },
      { c: "CORDEVOLE", s: [
        { n: "Cordevole a Ponte Mas", ids: ["VEN_277", "VEN_300001700"] },
        { n: "Cordevole a Sass Muss", ids: ["VEN_634", "VEN_300006280"] },
        { n: "Cordevole a Saviner", ids: ["VEN_6", "VEN_300000161"] },
        { n: "Cordevole ad Agordo", ids: ["VEN_649", "VEN_300006462"] },
        { n: "Cordevole ad Alleghe", ids: ["VEN_684", "VEN_300007024"] },
        { n: "Cordevole a Valle Lago", ids: ["DAO_10036"] },
        { n: "Cordevole a S.M. delle Grazie", ids: ["DAO_10039"] },
        { n: "Cordevole a S.Tomaso Agordino", ids: ["DAO_10040"] }
      ]},
      { c: "CORDEVOLE DI VISDENDE", s: [{ n: "Cordevole di Visdende a Cima Canale", ids: ["VEN_300000190"] }] },
      { c: "FIORENTINA", s: [{ n: "Fiorentina a Sottorovei", ids: ["VEN_242", "VEN_300000333"] }] },
      { c: "FRASSINE", s: [
        { n: "Frassine a Borgofrassine", ids: ["VEN_286", "VEN_300001725"] },
        { n: "Frassine a Brancaglia", ids: ["VEN_288", "VEN_300001727"] }
      ]},
      { c: "FRATTA", s: [
        { n: "Fratta a S.Salvaro", ids: ["VEN_325", "VEN_300001778"] },
        { n: "Fratta a Valli Mocenighe", ids: ["VEN_330", "VEN_300001784"] },
        { n: "Fratta a Zimella", ids: ["DAO_10172"] }
      ]},
      { c: "GORZONE", s: [
        { n: "Gorzone a Carmignano", ids: ["VEN_291", "VEN_300001730"] },
        { n: "Gorzone a Stanghella", ids: ["VEN_300001782"] }
      ]},
      { c: "GUÀ", s: [
        { n: "Cassa di espansione del fiume Gua' a Ponte Asse", ids: ["VEN_300001767"] },
        { n: "Gua' a Cologna Veneta", ids: ["VEN_300001734"] },
        { n: "Gua' a Lonigo", ids: ["VEN_304", "VEN_300001743"] },
        { n: "Gua' a Ponte Arzignano", ids: ["VEN_313", "VEN_300001766"] },
        { n: "Gua' a Ponte Asse", ids: ["VEN_555", "VEN_300003440"] },
        { n: "Gua' a Ponte Gua'", ids: ["VEN_300001770"] }
      ]},
      { c: "ILLASI", s: [
        { n: "Illasi a Badia Calavena (BIM Adige)", ids: ["VEN_606", "VEN_300005140"] },
        { n: "Progno d'Illasi a Tregnago", ids: ["DAO_10155"] },
        { n: "Progno d'Illasi a Caldiero", ids: ["DAO_10152"] }
      ] },
      { c: "ISARCO", s: [{ n: "Isarco a Bolzano Sud (BZ)", ids: ["VEN_300004420"] }] },
      { c: "LEMENE", s: [{ n: "Lemene a Portogruaro", ids: ["VEN_320", "VEN_300001773"] }] },
      { c: "LIVENZA", s: [
        { n: "Livenza a Cessalto", ids: ["VEN_294", "VEN_300001733"] },
        { n: "Livenza a La Salute di Livenza", ids: ["VEN_300", "VEN_300001739"] },
        { n: "Livenza a Meduna di Livenza", ids: ["VEN_306", "VEN_300001745"] },
        { n: "Livenza a Motta di Livenza", ids: ["VEN_401", "VEN_300002021"] },
        { n: "Livenza a Portobuffole'", ids: ["VEN_400", "VEN_300002020"] },
        { n: "Livenza a S.Cassiano (PN)", ids: ["VEN_300001822"] },
        { n: "Livenza a Tremeacque (PN)", ids: ["VEN_300001922"] }
      ]},
      { c: "MAÈ", s: [{ n: "Maè a Maresòn (Val di Zoldo)", ids: ["VEN_685", "VEN_300007025"] }] },
      { c: "MALCONTENTA", s: [{ n: "A7P - Malcontenta", ids: ["VEN_300004440"] }] },
      { c: "MARZENEGO", s: [{ n: "C2P - Marzenego", ids: ["VEN_300004442"] }] },
      { c: "MEDUNA", s: [
        { n: "Meduna a Pordenone (PN)", ids: ["VEN_300001820"] },
        { n: "Meduna a Prata di Pordenone (PN)", ids: ["VEN_300003260"] },
        { n: "Meduna a Tremeacque (PN)", ids: ["VEN_300001923"] },
        { n: "Meduna a Visinale di Sopra (PN)", ids: ["VEN_300001924"] }
      ]},
      { c: "MESCHIO", s: [
        { n: "Idrometro Ponte della Muda (TV)", ids: ["FVG_121_24"], aliasOf: "FVG_121_24" },
        { n: "Meschio a Borgo Campion", ids: ["VEN_462", "VEN_300002540"] },
        { n: "Meschio a Cordignano", ids: ["VEN_296", "VEN_300001735"] },
        { n: "Meschio a Ponte della Muda (PN)", ids: ["VEN_300001940"] },
        { n: "Meschio a Vittorio Veneto", ids: ["VEN_300002541"] }
      ]},
      { c: "MIS", s: [{ n: "Mis a Gena (Sospirolo)", ids: ["VEN_686", "VEN_300007026"] }] },
      { c: "MONTICANO", s: [
        { n: "Monticano a Fontanelle", ids: ["VEN_300001737"] },
        { n: "Monticano a Gorgo al Monticano", ids: ["VEN_300001738"] },
        { n: "Monticano a Oderzo", ids: ["VEN_310", "VEN_300001763"] },
        { n: "Monticano a Vazzola", ids: ["VEN_331", "VEN_300001785"] }
      ]},
      { c: "MUSON DEI SASSI", s: [
        { n: "Muson dei Sassi a Cadoneghe", ids: ["VEN_645", "VEN_300006420"] },
        { n: "Muson dei Sassi a Castelfranco Veneto", ids: ["VEN_300001731"] },
        { n: "Muson dei Sassi ad Asolo", ids: ["VEN_300003340"] },
        { n: "Muson dei Sassi a Loreggia", ids: ["DAO_10225"] },
        { n: "Muson a Loria", ids: ["DAO_1158"] }
      ]},
      { c: "PADOLA", s: [{ n: "Padola a Santo Stefano", ids: ["VEN_62", "VEN_300000191"] }] },
      { c: "PESCOLA", s: [{ n: "Poscola a Trissino", ids: ["VEN_636"] }] },
      { c: "PIAVE", s: [
        { n: "Piave a Belluno 2", ids: ["VEN_627"] },
        { n: "Piave a Belluno Ponte Vittoria", ids: ["VEN_271", "VEN_300001660"] },
        { n: "Piave a Quero-Vas", ids: ["VEN_661"] },
        { n: "Piave a Busche", ids: ["VEN_628", "VEN_300006120"] },
        { n: "Piave a Davestra", ids: ["VEN_652", "VEN_300006465"] },
        { n: "Piave a Eraclea", ids: ["VEN_297", "VEN_300001736"] },
        { n: "Piave a Longarone", ids: ["VEN_651", "VEN_300006464"] },
        { n: "Piave a Nervesa della Battaglia", ids: ["VEN_309", "VEN_300001762"] },
        { n: "Piave a Ponte della Lasta", ids: ["VEN_406", "VEN_300002080"] },
        { n: "Piave a Ponte di Piave", ids: ["VEN_316", "VEN_300001769"] },
        { n: "Piave a S.Dona' di Piave", ids: ["VEN_323", "VEN_300001776"] },
        { n: "Piave a Segusino", ids: ["VEN_327", "VEN_300001781"] },
        { n: "Piave a Cortellazzo", ids: ["DAO_1156"] },
        { n: "Piave a Ponte dei Granatieri", ids: ["DAO_1159"] }
      ]},
      { c: "PO", s: [
        { n: "Po a Boretto (RE)", ids: ["VEN_300002180"] },
        { n: "Po a Cavanella Po", ids: ["VEN_560", "VEN_300003620"] },
        { n: "Po a Ficarolo", ids: ["VEN_399", "VEN_300002000"] },
        { n: "Po a Piacenza (PC)", ids: ["VEN_300002185"] },
        { n: "Po a Pila", ids: ["VEN_561", "VEN_300003621"] },
        { n: "Po a Polesella", ids: ["VEN_562", "VEN_300003622"] },
        { n: "Po a Pontelagoscuro", ids: ["VEN_300002187"] },
        { n: "Po a Porto Barricata", ids: ["VEN_552", "VEN_300003300"] },
        { n: "Po a Porto Levante", ids: ["VEN_319", "VEN_300001772"] }
      ]},
      { c: "POSINA", s: [
        { n: "Posina a Bazzoni (Posina)", ids: ["VEN_194", "VEN_300000241"] },
        { n: "Posina a Stancari", ids: ["VEN_407", "VEN_300002081"] }
      ]},
      { c: "RETRONE", s: [
        { n: "Retrone a Creazzo", ids: ["VEN_635"] },
        { n: "Retrone a Vicenza S.Agostino", ids: ["VEN_300001774"] }
      ]},
      { c: "SILE", s: [{ n: "Sile a Santa Cristina", ids: ["VEN_644", "VEN_300006400"] }] },
      { c: "SONNA", s: [{ n: "Sonna a Feltre", ids: ["VEN_66", "VEN_300000193"] }] },
      { c: "SQUARANTO", s: [
        { n: "Squaranto a Pigozzo", ids: ["VEN_571", "VEN_300003960"] },
        { n: "Squaranto a Verona", ids: ["DAO_10154"] }
      ] },
      { c: "STIZZON", s: [{ n: "Stizzon a Seren del Grappa", ids: ["VEN_650", "VEN_300006463"] }] },
      { c: "TAGLIAMENTO", s: [
        { n: "Tagliamento a Braulins (UD)", ids: ["VEN_300003240"] },
        { n: "Tagliamento a Latisana 1 (UD)", ids: ["VEN_300001843"] },
        { n: "Tagliamento a Latisana 2 (UD)", ids: ["VEN_300001844"] },
        { n: "Tagliamento a Madrisio (PN)", ids: ["VEN_300001827"] },
        { n: "Tagliamento a Ponte della Delizia (PN)", ids: ["VEN_300001826"] },
        { n: "Tagliamento a Venzone 1 (UD)", ids: ["VEN_300001841"] },
        { n: "Tagliamento a Venzone 2 (UD)", ids: ["VEN_300001842"] },
        { n: "Lignano Sabbiadoro T.SI.T.01", ids: ["DAO_9242"] }
      ]},
      { c: "TEGNAS", s: [{ n: "Tegnas a Taibon", ids: ["DAO_419"] }] },
      { c: "TESINA", s: [
        { n: "Tesina a Bolzano Vicentino", ids: ["VEN_285", "VEN_300001724"] },
        { n: "Tesina a Lupia", ids: ["DAO_1161"] }
      ] },
      { c: "TESINA PADOVANO", s: [{ n: "Tesina Padovano a Veggiano", ids: ["VEN_444", "VEN_300002320"] }] },
      { c: "TURRIGA", s: [{ n: "Turriga a Visome (Belluno)", ids: ["VEN_687", "VEN_300007027"] }] },
      { c: "VELA", s: [{ n: "G1P - Vela", ids: ["VEN_300004444"] }] },
      { c: "ZERO", s: [{ n: "B2P - Zero", ids: ["VEN_300004441"] }] },
      { c: "LUGUGNANA", s: [{ n: "Fossalta di Portogruaro", ids: ["DAO_417"] }] },
      { c: "LONCON", s: [{ n: "Pramaggiore", ids: ["DAO_418"] }] },
      { c: "LEOGRA", s: [{ n: "Leogra a Schio-Liviera", ids: ["DAO_1169"] }] },
      { c: "OROLO", s: [{ n: "Orolo a Motta", ids: ["DAO_1171"] }] },
      { c: "VALGADENA", s: [{ n: "Valgadena a Valstagna", ids: ["DAO_1173"] }] },
      { c: "CAVRATO", s: [{ n: "Cavrato", ids: ["DAO_9241"] }] },
      { c: "PROGNETTO LENA", s: [{ n: "Prognetto Lena a Pescantina", ids: ["DAO_10148"] }] },
      { c: "PROGNO DI MEZZANE", s: [{ n: "Progno a Mezzane di Sotto", ids: ["DAO_10150"] }] },
      { c: "PROGNO DI NEGRAR", s: [{ n: "Progno a Negrar di Verona", ids: ["DAO_10151"] }] },
      { c: "PROGNO DI FUMANE", s: [{ n: "Progno a San Pietro in Cariano", ids: ["DAO_10307"] }] },
      { c: "TASSO", s: [
        { n: "Tasso a Caprino Veronese", ids: ["DAO_10153"] },
        { n: "Tasso a Cavaion Veronese", ids: ["DAO_10159"] }
      ] },
      { c: "TRAMIGNA", s: [
        { n: "Tramigna a San Bonifacio", ids: ["DAO_10160"] },
        { n: "Tramigna a Soave (ponte SP37a)", ids: ["DAO_10161"] }
      ] },
      { c: "FIBBIO", s: [{ n: "Fibbio a S. Martino Buon Albergo", ids: ["DAO_10166"] }] },
      { c: "ASSA", s: [{ n: "Assa a Pedescala", ids: ["DAO_1165"] }] },
      { c: "CERESONE", s: [{ n: "Ceresone a Camisano Vicentino", ids: ["DAO_1166"] }] },
      { c: "ZUNAIA", s: [{ n: "Zunaia ad Alleghe", ids: ["DAO_10038"] }] },
      { c: "PROGNO DI VALPANTENA", s: [
        { n: "Progno a Grezzana", ids: ["DAO_10149"] },
        { n: "Progno di Valpantena a Verona", ids: ["DAO_10158"] }
      ] },
      { c: "ZERPANO", s: [{ n: "Collettore Zerpano a Veronella", ids: ["DAO_10174"] }] },
      { c: "SAVA", s: [{ n: "Canale SAVA a Ronco all'Adige", ids: ["DAO_10222"] }] }
    ],
    LAGHI: [
      { n: "ALLEGHE - Lago di Alleghe", ids: ["DAO_10041"] },
      { n: "Lago di Garda a Peschiera Navigarda", ids: ["VEN_312", "VEN_300001765"] }
    ],
    MARE: [],
    "NON OPERATIVE": [
      { n: "Bardolino - Calmasino (VR)", ids: ["VEN_118"] },
      { n: "Belluno - aeroporto (BL)", ids: ["VEN_264"] },
      { n: "Cavallino Treporti (VE)", ids: ["VEN_160"] },
      { n: "Eraclea - Torre di Fine (VE)", ids: ["VEN_662"] },
      { n: "Malo (VI)", ids: ["VEN_134"] },
      { n: "Pila - Porto Peschereccio (Porto Tolle) (RO)", ids: ["VEN_663"] },
      { n: "Porto Tolle - Pradon (RO)", ids: ["VEN_101"] },
      { n: "Teolo (PD)", ids: ["VEN_170"] },
      { n: "Treviso (TV)", ids: ["VEN_220"] },
      { n: "Venezia - Istituto Cavanis (VE)", ids: ["VEN_252"] }
    ]
  },
  FVG: {
    FIUMI: [
      { c: "ALBA", s: [{ n: "Idrometro Andreis (PN)", ids: ["FVG_182_24"] }] },
      { c: "ALBERONE", s: [{ n: "Azzida", ids: ["FVG_9_24"] }] },
      { c: "ARZINO", s: [
        { n: "Idrometro Ponte Armistizio - Forgaria Nel Friuli (UD)", ids: ["FVG_118_24"] },
        { n: "San Francesco idro", ids: ["FVG_156_24"] }
      ]},
      { c: "AUPA", s: [{ n: "Pradis T. Aupa", ids: ["FVG_134_24"] }] },
      { c: "AUSA", s: [{ n: "Muscoli", ids: ["FVG_97_24"] }] },
      { c: "BOMBASO", s: [{ n: "Pramollo", ids: ["FVG_135_24"] }] },
      { c: "BUT", s: [
        { n: "Idrometro Tolmezzo (UD)", ids: ["FVG_179_24"] },
        { n: "Terme di Arta", ids: ["FVG_176_24", "FVG_176_25"] }
      ]},
      { c: "CALTEA", s: [{ n: "Caltea", ids: ["FVG_18_24"] }] },
      { c: "CELLINA", s: [
        { n: "Cellina Prescudin idro", ids: ["FVG_241_24"] },
        { n: "Cellina Vajont", ids: ["FVG_27_24"] },
        { n: "Lesis (ex Claut)", ids: ["FVG_75_24"] }
      ]},
      { c: "CHIARÒ", s: [{ n: "Torreano T. Chiarò", ids: ["FVG_181_24"] }] },
      { c: "CHIARSO", s: [
        { n: "Cedarchis", ids: ["FVG_25_24", "FVG_25_25"] },
        { n: "Ponte Lovea", ids: ["FVG_123_24"] }
      ]},
      { c: "CIMOLIANA", s: [{ n: "Idrometro Cimolais (PN)", ids: ["FVG_34_24"] }] },
      { c: "COLVERA", s: [
        { n: "Maniago", ids: ["FVG_85_24"] },
        { n: "Tesis T. Colvera", ids: ["FVG_177_24"] }
      ]},
      { c: "CORMOR", s: [
        { n: "Basaldella", ids: ["FVG_12_24"] },
        { n: "Sant'Andrat del Cormor", ids: ["FVG_154_24"] },
        { n: "Tavagnacco", ids: ["FVG_175_24"] },
        { n: "Zavattina T. Cormor", ids: ["FVG_205_24"] }
      ]},
      { c: "CORNAPPO", s: [
        { n: "Molmentet", ids: ["FVG_91_24"] },
        { n: "Ponte Sambo", ids: ["FVG_124_24"] }
      ]},
      { c: "CORNIA", s: [{ n: "Villotta di Chions", ids: ["FVG_201_24"] }] },
      { c: "CORNO DI ROSAZZO", s: [{ n: "Corno di Rosazzo", ids: ["FVG_49_24"] }] },
      { c: "CORNO – FIUME", s: [{ n: "Chiarisacco F. Corno", ids: ["FVG_573_24"] }] },
      { c: "CORNO – TORRENTE", s: [
        { n: "Codroipo", ids: ["FVG_39_24"] },
        { n: "Coseano", ids: ["FVG_50_24"] },
        { n: "Scolmatore Corno Tag.", ids: ["FVG_513_24"] }
      ]},
      { c: "COSA", s: [
        { n: "Travesio", ids: ["FVG_186_24"] },
        { n: "Vacile", ids: ["FVG_196_24"] }
      ]},
      { c: "DEGANO", s: [
        { n: "Comeglians (new)", ids: ["FVG_612_24"] },
        { n: "Ovaro Muina", ids: ["FVG_596_24"] },
        { n: "Villa Santina T. Degano", ids: ["FVG_199_24"] }
      ]},
      { c: "FELLA", s: [
        { n: "Dogna", ids: ["FVG_53_24"] },
        { n: "Idrometro Chiusaforte (UD)", ids: ["FVG_32_24"] },
        { n: "Malborghetto F. Fella", ids: ["FVG_81_24"] },
        { n: "Moggio Udinese", ids: ["FVG_90_24"] },
        { n: "Pontebba Idro Fella", ids: ["FVG_126_24"] }
      ]},
      { c: "FIUME", s: [
        { n: "Pescincanna", ids: ["FVG_114_24"] },
        { n: "Squarzare", ids: ["FVG_171_24"] }
      ]},
      { c: "GORGAZZO", s: [{ n: "Gorgazzo Idro", ids: ["FVG_587_24"] }] },
      { c: "GRIVÒ", s: [{ n: "Faedis T. Grivò", ids: ["FVG_55_24"] }] },
      { c: "ISONZO", s: [
        { n: "Gorizia idro", ids: ["FVG_66_24"] },
        { n: "Gradisca", ids: ["FVG_67_24"] },
        { n: "Pieris", ids: ["FVG_115_24"] },
        { n: "Turriaco", ids: ["FVG_192_24"] }
      ]},
      { c: "JUDRIO", s: [
        { n: "Medea F.Judrio", ids: ["FVG_630_24"] },
        { n: "Prepotto", ids: ["FVG_141_24"] },
        { n: "Visinale F.Judrio", ids: ["FVG_631_24"] }
      ]},
      { c: "LEMENE", s: [{ n: "Stalis", ids: ["FVG_172_24"] }] },
      { c: "LIVENZA", s: [
        { n: "Fiaschetti", ids: ["FVG_58_24"] },
        { n: "Sacile", ids: ["FVG_543_24"] },
        { n: "San Cassiano", ids: ["FVG_155_24"] },
        { n: "Tremeacque Livenza", ids: ["FVG_187_24"] }
      ]},
      { c: "MARTIGNACCO", s: [{ n: "Lestizza", ids: ["FVG_76_24"] }] },
      { c: "MEDUNA", s: [
        { n: "Arba", ids: ["FVG_5_24"] },
        { n: "Meduno", ids: ["FVG_89_24"] },
        { n: "Ponte di Corva sul fiume Meduna", ids: ["FVG_579_24"] },
        { n: "Pordenone Meduna", ids: ["FVG_130_24"] },
        { n: "Prata di Pordenone F. Meduna", ids: ["FVG_137_24"] },
        { n: "Tremeacque Meduna", ids: ["FVG_188_24"] },
        { n: "Visinale di Sopra", ids: ["FVG_204_24"] }
      ]},
      { c: "MESCHIO", s: [{ n: "Idrometro Ponte della Muda (TV)", ids: ["FVG_121_24"] }] },
      { c: "MOLINA", s: [
        { n: "Attimis", ids: ["FVG_7_24"] },
        { n: "Cerneglons", ids: ["FVG_29_24"] },
        { n: "Selvis", ids: ["FVG_168_24"] }
      ]},
      { c: "MOLINI", s: [{ n: "Arzenutto", ids: ["FVG_6_24"] }] },
      { c: "NATISONE", s: [
        { n: "Cividale idro", ids: ["FVG_35_24"] },
        { n: "Manzano", ids: ["FVG_86_24"] },
        { n: "Pulfero", ids: ["FVG_144_24"] }
      ]},
      { c: "NONCELLO", s: [{ n: "Pordenone Noncello", ids: ["FVG_132_24"] }] },
      { c: "PENTINA", s: [{ n: "Pentina", ids: ["FVG_112_24"] }] },
      { c: "PESARINA", s: [{ n: "Prato Carnico", ids: ["FVG_139_24"] }] },
      { c: "PONTEBBANA", s: [{ n: "Pontebba T. Pontebbana", ids: ["FVG_128_24"] }] },
      { c: "REGHENA", s: [{ n: "Mure", ids: ["FVG_96_24"] }] },
      { c: "RESIA", s: [
        { n: "Resia idro", ids: ["FVG_628_24"] },
        { n: "Resiutta", ids: ["FVG_147_24"] }
      ]},
      { c: "REVONCHIO", s: [{ n: "Muzzana Rio Revonchio", ids: ["FVG_99_24"] }] },
      { c: "RIO DEL LAGO", s: [{ n: "Idrometro Cave del Predil (UD)", ids: ["FVG_24_24"] }] },
      { c: "ROSANDRA", s: [{ n: "Francovez Rosandra", ids: ["FVG_602_24"] }] },
      { c: "SENTIRONE", s: [{ n: "Prata di Sopra", ids: ["FVG_138_24"] }] },
      { c: "SETTIMANA", s: [{ n: "Settimana Briglia", ids: ["FVG_169_24"] }] },
      { c: "SILE", s: [
        { n: "Panigai", ids: ["FVG_106_24"] },
        { n: "Zuiano", ids: ["FVG_209_24"] }
      ]},
      { c: "SLIZZA", s: [
        { n: "Tarvisio", ids: ["FVG_174_24"] },
        { n: "Tarvisio Cave", ids: ["FVG_572_24"] },
        { n: "Tarvisio Coccau", ids: ["FVG_571_24"] }
      ]},
      { c: "STELLA", s: [
        { n: "Ariis Idro", ids: ["FVG_597_24"] },
        { n: "Palazzolo dello Stella", ids: ["FVG_104_24"] },
        { n: "Pocenia", ids: ["FVG_117_24"] }
      ]},
      { c: "TAGLIAMENTO", s: [
        { n: "Bevazzana", ids: ["FVG_583_24"] },
        { n: "Dignano", ids: ["FVG_51_24"] },
        { n: "Idrometro Forni di Sopra (UD)", ids: ["FVG_529_24"] },
        { n: "Idrometro Venzone (UD)", ids: ["FVG_526_24", "FVG_526_25"] },
        { n: "Idrometro Villuzza (UD)", ids: ["FVG_202_24"] },
        { n: "Invillino F. Tagliamento", ids: ["FVG_540_24"] },
        { n: "Latisana 1 idro", ids: ["FVG_240_24"] },
        { n: "Latisana 2 ss14 idro", ids: ["FVG_239_24"] },
        { n: "Madrisio", ids: ["FVG_79_24", "FVG_79_25", "FVG_79_26"] },
        { n: "Ponte Avons", ids: ["FVG_119_24"] },
        { n: "Ponte Delizia", ids: ["FVG_120_24"] },
        { n: "Volta di Latisana", ids: ["DAO_9244"] }
      ]},
      { c: "TORRE", s: [
        { n: "Cerneglons T.Torre", ids: ["FVG_30_24"] },
        { n: "Musi (nivometrica)", ids: ["FVG_98_24"] },
        { n: "Ponte di Nimis", ids: ["FVG_122_24"] },
        { n: "Tarcento Idro", ids: ["FVG_550_24"] },
        { n: "Villesse", ids: ["FVG_200_24"] },
        { n: "Viscone", ids: ["FVG_203_24"] },
        { n: "Zompitta idro", ids: ["FVG_207_24"] }
      ]},
      { c: "UQUA", s: [{ n: "Ugovizza Uque", ids: ["FVG_195_24"] }] },
      { c: "VERSA", s: [
        { n: "La Baita Idro", ids: ["FVG_71_24"] },
        { n: "Mariano del Friuli (IDRO)", ids: ["FVG_88_24"] },
        { n: "Oblino", ids: ["FVG_100_24"] },
        { n: "Ponte di Versa", ids: ["FVG_125_24"] }
      ]},
      { c: "VIPACCO", s: [{ n: "Savogna d'Isonzo", ids: ["FVG_165_24"] }] }
    ],
    LAGHI: [
      { n: "Barcis invaso", ids: ["FVG_11_24"] },
      { n: "Cà Selva invaso", ids: ["FVG_16_24"] },
      { n: "Cà Zul invaso", ids: ["FVG_17_24"] },
      { n: "Ravedis invaso", ids: ["FVG_524_24"] },
      { n: "Tramonti invaso", ids: ["FVG_185_24"] }
    ],
    MARE: [
      { n: "Bevazzana", ids: ["FVG_583_86"] },
      { n: "Foce Isonzo", ids: ["FVG_589_24"] },
      { n: "Grado Marea", ids: ["FVG_68_24", "FVG_68_86"] },
      { n: "ISPRA Muggia marea", ids: ["FVG_644_24", "FVG_644_86"] },
      { n: "Idrometro SGRI Porto Buso - Grado (GO)", ids: ["FVG_633_24"] },
      { n: "Lignano marea", ids: ["FVG_77_24", "FVG_77_86"] },
      { n: "Marano Lagunare", ids: ["FVG_87_24", "FVG_87_86"] },
      { n: "Monfalcone", ids: ["FVG_92_24", "FVG_92_86"] },
      { n: "Porto Nogaro Marea", ids: ["FVG_626_24", "FVG_626_86"] },
      { n: "Trieste Marea", ids: ["FVG_502_24", "FVG_502_86"] }
    ],
    "NON OPERATIVE": [
      { n: "Ampezzo", ids: ["FVG_598_23"] },
      { n: "Bocca di Primero - DWRG3", ids: ["FVG_577_50", "FVG_577_51"] },
      { n: "Campone", ids: ["FVG_19_23"] },
      { n: "Casera Pradut", ids: ["FVG_21_23"] },
      { n: "Casera Zoufplan bassa", ids: ["FVG_22_23"] },
      { n: "Collina", ids: ["FVG_42_23"] },
      { n: "Colugna", ids: ["FVG_45_24"] },
      { n: "Enemonzo", ids: ["FVG_549_23"] },
      { n: "Erto e Casso", ids: ["FVG_54_23"] },
      { n: "Forcella Savalons", ids: ["FVG_60_23"] },
      { n: "Forni Avoltri", ids: ["FVG_61_23"] },
      { n: "Fusine Alpe del lago", ids: ["FVG_63_23"] },
      { n: "Isola Sant'Andrea - DWRG2", ids: ["FVG_576_50", "FVG_576_51"] },
      { n: "Largo di Grado - DWRG1", ids: ["FVG_575_50", "FVG_575_51"] },
      { n: "Livinal Lunc", ids: ["FVG_541_23"] },
      { n: "Malga Acomizza", ids: ["FVG_82_23"] },
      { n: "Malga Plotta", ids: ["FVG_84_23"] },
      { n: "Paluzza", ids: ["FVG_105_23"] },
      { n: "Passo della Mauria", ids: ["FVG_604_23"] },
      { n: "Passo Pramollo", ids: ["FVG_108_23"] },
      { n: "Passo Predil", ids: ["FVG_109_23"] },
      { n: "Paularo", ids: ["FVG_110_23"] },
      { n: "Pontebba T. P.", ids: ["FVG_127_23"] },
      { n: "Pramosio", ids: ["FVG_136_23"] },
      { n: "Prescudin", ids: ["FVG_142_23"] },
      { n: "Ravascletto", ids: ["FVG_145_23"] },
      { n: "Rifugio Maniago", ids: ["FVG_149_23"] },
      { n: "Rifugio Pordenone", ids: ["FVG_151_23"] },
      { n: "Sella Chianzutan", ids: ["FVG_166_23"] },
      { n: "Sella di Sompdogna", ids: ["FVG_167_23"] },
      { n: "Tramonti di Sotto", ids: ["FVG_184_23"] },
      { n: "Val dei Sass NIVO", ids: ["FVG_611_23"] },
      { n: "Val Saisera", ids: ["FVG_609_23"] }
    ]
  }
};

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}
function asObject(value) { return value && typeof value === "object" && !Array.isArray(value) ? value : {}; }
function cleanText(value) { return String(value ?? "").replace(/\s+/g, " ").trim(); }
function htmlEscape(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "'" })[ch]);
}
function stationNameKey(value) { return cleanText(value).toLocaleLowerCase("it"); }
function parseCsvRow(line) {
  const cells = []; let cell = "", quoted = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (ch === '"') {
      if (quoted && line[i + 1] === '"') { cell += '"'; i++; }
      else quoted = !quoted;
    } else if (ch === "," && !quoted) { cells.push(cell); cell = ""; }
    else cell += ch;
  }
  cells.push(cell);
  return cells;
}
async function loadStationNameOverrides() {
  const now = Date.now();
  if (stationNameOverridesCache.expiresAt > now) return stationNameOverridesCache.names;
  try {
    const response = await fetch(SHEET_CSV_URL, { headers: { Accept: "text/csv" } });
    if (!response.ok) throw new Error("HTTP " + response.status);
    const csv = await response.text();
    const lines = csv.replace(/^\uFEFF/, "").split(/\r?\n/).filter((line) => line.trim());
    const names = {};
    for (const line of lines.slice(1)) {
      const [original = "", custom = ""] = parseCsvRow(line);
      const key = stationNameKey(original), value = cleanText(custom);
      if (key && value) names[key] = value;
    }
    stationNameOverridesCache = { expiresAt: now + 5 * 60 * 1000, names };
    return names;
  } catch (error) {
    console.error("Lettura nomi personalizzati Google Sheets non riuscita:", error);
    return stationNameOverridesCache.names || {};
  }
}
function displayStationName(original, overrides) {
  const key = stationNameKey(original);
  const alias = Object.values(overrides || {}).find((name) => stationNameKey(name) === key);
  return alias || (key && overrides?.[key]) || cleanText(original) || "Stazione";
}
function displayFilterStationName(value, stations, state, overrides) {
  const canonical = resolveStationName(value, overrides);
  const needle = stationNameKey(canonical);
  const station = (stations || []).find((st) => {
    if (stationNameKey(st.n) === needle) return true;
    const rec = resolveBestRecord(state, st)?.rec;
    const names = [rec?.nome, rec?.corpo_idrico, rec?.sensore].map(stationNameKey).filter(Boolean);
    return names.some((name) => name === needle || name.includes(needle) || needle.includes(name));
  });
  if (station) {
    const rec = resolveBestRecord(state, station)?.rec;
    return displayStationName(rec?.nome, overrides) !== cleanText(rec?.nome)
      ? displayStationName(rec.nome, overrides)
      : displayStationName(station.n, overrides);
  }
  return displayStationName(value, overrides);
}

function resolveStationName(value, overrides) {
  const wanted = stationNameKey(value);
  if (!wanted) return cleanText(value);
  for (const [original, custom] of Object.entries(overrides || {})) {
    if (stationNameKey(custom) === wanted) return original;
  }
  return cleanText(value);
}
function adminIds(env) {
  const ids = new Set([INITIAL_ADMIN_ID]);
  for (const id of String(env.ADMIN_TELEGRAM_IDS || "").split(",")) if (/^\d+$/.test(id.trim())) ids.add(id.trim());
  return ids;
}
function validTelegramId(value) { return /^\d{5,15}$/.test(String(value ?? "")); }
function prefsKey(id) { return "user_prefs:" + id; }
function stateKey(id) { return "user_state:" + id; }
function authKey(id) { return "authorized_user:" + id; }

async function readRaw(env, key) {
  const row = await env.DB.prepare("SELECT value FROM bot_data WHERE key = ?1 LIMIT 1").bind(key).first();
  return row ? row.value : null;
}
async function writeRaw(env, key, value) {
  await env.DB.prepare("INSERT INTO bot_data (key, value, updated_at) VALUES (?1, ?2, datetime('now')) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')").bind(key, value).run();
}
async function readJson(env, key, fallback) {
  const raw = await readRaw(env, key);
  if (raw === null) return fallback;
  try { return JSON.parse(raw); } catch { return fallback; }
}
async function writeJson(env, key, value) { await writeRaw(env, key, JSON.stringify(value)); }
async function getPrefs(env, id) {
  return { ...DEFAULT_PREFS, ...asObject(await readJson(env, prefsKey(id), DEFAULT_PREFS)) };
}
async function savePrefs(env, id, prefs) {
  const safe = {
    filtri: Array.isArray(prefs.filtri) ? prefs.filtri.map(cleanText).filter(Boolean).slice(0, 200) : [],
    soglie_manuali: asObject(prefs.soglie_manuali),
    portal_bacini: Array.isArray(prefs.portal_bacini) ? [...new Set(prefs.portal_bacini.map(Number).filter((id) => PORTAL_BASINS.some((basin) => basin.id === id)))].sort((a, b) => a - b) : [],
    pending_cmd: String(prefs.pending_cmd || "").slice(0, 40),
    pending_staz: String(prefs.pending_staz || "").slice(0, 200),
    last_update_id: Math.max(0, Number(prefs.last_update_id) || 0),
  };
  await writeJson(env, prefsKey(id), safe);
}
async function isAuthorized(env, id) {
  if (adminIds(env).has(String(id))) return true;
  return (await readRaw(env, authKey(id))) === "1";
}
async function authorize(env, id) {
  await writeRaw(env, authKey(id), "1");
  await env.DB.prepare("DELETE FROM bot_data WHERE key = ?1").bind("access_request:" + id).run();
}
async function revoke(env, id) {
  if (adminIds(env).has(String(id))) return false;
  await writeRaw(env, authKey(id), "0");
  return true;
}
async function listUsers(env) {
  const result = await env.DB.prepare("SELECT key, value FROM bot_data WHERE key LIKE 'authorized_user:%' ORDER BY key").bind().all();
  const ids = new Set(adminIds(env));
  for (const row of result.results || []) {
    const id = String(row.key).slice("authorized_user:".length);
    if (row.value === "1" && validTelegramId(id)) ids.add(id);
  }
  return [...ids].sort((a, b) => a.localeCompare(b, "en", { numeric: true }));
}
function splitTelegramMessage(text, maxLength = 3700) {
  const paragraphs = String(text || " ").split(/\n{2,}/);
  const chunks = [];
  let current = "";

  for (const paragraph of paragraphs) {
    // I messaggi di stato sono composti da paragrafi autonomi (tag HTML chiusi).
    // Se un singolo paragrafo fosse troppo lungo, prova prima a dividerlo per riga.
    const parts = [];
    if (paragraph.length <= maxLength) {
      parts.push(paragraph);
    } else {
      for (const line of paragraph.split("\n")) {
        if (line.length <= maxLength) {
          parts.push(line);
        } else {
          // Caso anomalo: evita comunque richieste oltre il limite Telegram.
          for (let i = 0; i < line.length; i += maxLength) {
            parts.push(line.slice(i, i + maxLength));
          }
        }
      }
    }

    for (const part of parts) {
      const candidate = current ? current + "\n\n" + part : part;
      if (candidate.length > maxLength && current) {
        chunks.push(current);
        current = part;
      } else {
        current = candidate;
      }
    }
  }

  if (current) chunks.push(current);
  return chunks.length ? chunks : [" "];
}

async function sendTelegram(env, chatId, text, replyMarkup = null, parseMode = "HTML") {
  const chunks = splitTelegramMessage(text);
  for (let i = 0; i < chunks.length; i++) {
    const response = await fetch("https://api.telegram.org/bot" + env.TELEGRAM_TOKEN + "/sendMessage", {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ chat_id: String(chatId), text: chunks[i], ...(parseMode ? { parse_mode: parseMode } : {}), disable_web_page_preview: true, ...(i === 0 && replyMarkup ? { reply_markup: replyMarkup } : {}) }),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.ok) throw new Error("Telegram sendMessage failed: " + (result.description || response.status));
  }
}
async function answerCallback(env, callbackId, text = "") {
  if (!callbackId) return;
  await fetch("https://api.telegram.org/bot" + env.TELEGRAM_TOKEN + "/answerCallbackQuery", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ callback_query_id: callbackId, text: text || undefined }),
  });
}

/* NOTIFICA RICHIESTE DI ACCESSO */
async function notifyAccessRequest(env, user) {
  const id = String(user?.id ?? "");
  if (!validTelegramId(id)) return;

  const key = "access_request:" + id;
  const previous = await readJson(env, key, null);
  if (previous?.status === "pending" && previous?.notified === true) return;

  const firstName = cleanText(user?.first_name || "");
  const lastName = cleanText(user?.last_name || "");
  const username = cleanText(user?.username || "");
  const fullName = [firstName, lastName].filter(Boolean).join(" ") || "Nome non disponibile";

  const message =
    "🔔 <b>Nuova richiesta di accesso</b>\n\n" +
    "👤 Nome: " + htmlEscape(fullName) + "\n" +
    "🔹 Username: " + (username ? "@" + htmlEscape(username) : "non disponibile") + "\n" +
    "🆔 ID Telegram: <code>" + id + "</code>\n\n" +
    "Per autorizzarlo, invia al bot:\n<code>/autorizza " + id + "</code>";

  let notified = false;
  for (const adminId of adminIds(env)) {
    try {
      await sendTelegram(env, adminId, message);
      notified = true;
    } catch (error) {
      console.error("Impossibile notificare l'amministratore " + adminId + ":", error?.message || error);
    }
  }

  await writeJson(env, key, {
    status: "pending",
    notified,
    requested_at: previous?.requested_at || new Date().toISOString(),
    telegram_id: id,
    username: username || null,
    name: fullName
  });
}

/* GESTIONE SOGLIE */
function parseThresholds(text) {
  const parts = cleanText(text).split(" ");
  if (![3, 4, 5].includes(parts.length)) return null;

  const values = parts.map((part) => {
    const token = part.toLowerCase();
    if (part === "-" || token === "default") return token;
    if (!/^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)$/.test(part)) return null;
    const n = Number(part.replace(",", "."));
    return Number.isFinite(n) ? n : null;
  });

  if (values.some((v) => v === null)) return null;

  const alertValues = values
    .slice(0, values.length === 5 ? 4 : values.length)
    .filter((v) => typeof v === "number");

  for (let i = 1; i < alertValues.length; i++) {
    if (alertValues[i - 1] >= alertValues[i]) return null;
  }

  if (
    values.length === 5 &&
    typeof values[0] === "number" &&
    typeof values[4] === "number" &&
    values[4] >= values[0]
  ) return null;

  return values;
}

function setOverrides(custom, station, values) {
  const current = custom[station] && typeof custom[station] === "object"
    ? { ...custom[station] }
    : (custom[station] !== undefined ? { s1: custom[station] } : {});

  const keys = values.length === 5
    ? ["s1", "s2", "s3", "s4", "s0"]
    : values.length === 4
      ? ["s1", "s2", "s3", "s4"]
      : ["s1", "s2", "s3"];

  keys.forEach((key, i) => {
    if (values[i] === "default") delete current[key];
    else if (values[i] !== "-") current[key] = values[i];
  });

  if (Object.keys(current).length) custom[station] = current;
  else delete custom[station];
}

function thresholdText(value) {
  const n = Number(value);
  return value === undefined || value === null || value === "" || !Number.isFinite(n)
    ? "N.D."
    : n.toFixed(2) + " m";
}

function helpText() {
  return "<b>Comandi disponibili</b>\n" +
    "/bacini — scegli i bacini per segnalazioni e allarmi CO\n" +
    "/aggiungi — naviga per regione, categoria e corso d'acqua\n" +
    "/rimuovi — rimuove un filtro attivo\n" +
    "/soglia — imposta S1, S2, S3, S4 e S0 (rientro) per stazione\n" +
    "/lista — mostra filtri e soglie per regione\n" +
    "/aggiungitutte — attiva il monitoraggio di tutte le stazioni\n" +
    "/rimuovitutte — disattiva il monitoraggio di tutte le stazioni\n" +
    "/stato — riepilogo livelli idrometrici per regione\n" +
    "/annulla — annulla l'operazione in corso\n\n" +
    "Il bot è indipendente e non sostituisce le allerte ufficiali.";
}

/* NAVIGAZIONE AD ALBERO E RISOLUZIONE RECORD IDROMETRI */
function regionLabel(r) {
  return REGION_META[r]?.label || r;
}

function getAllStationsForRegion(region) {
  const tree = MENU_TREE[region];
  if (!tree) return [];
  const out = [];
  for (const cat of CAT_ORDER) {
    if (cat === "FIUMI") {
      for (const river of tree.FIUMI || []) {
        for (const st of river.s || []) out.push({ ...st, cat, river: river.c });
      }
    } else {
      for (const st of tree[cat] || []) out.push({ ...st, cat, river: null });
    }
  }
  return out;
}

function measurementTimestamp(raw) {
  const value = cleanText(raw || "");
  if (!value) return null;
  const iso = Date.parse(value);
  if (Number.isFinite(iso)) return iso;
  const m = /^(\d{1,2})[\/.-](\d{1,2})[\/.-](\d{2,4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$/.exec(value);
  if (!m) return null;
  const day = Number(m[1]), month = Number(m[2]) - 1;
  let year = Number(m[3]);
  if (year < 100) year += year >= 70 ? 1900 : 2000;
  const hour = Number(m[4] || 0), minute = Number(m[5] || 0), second = Number(m[6] || 0);
  const wall = Date.UTC(year, month, day, hour, minute, second);
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: "Europe/Rome", timeZoneName: "shortOffset" }).formatToParts(new Date(wall));
  const zone = parts.find((x) => x.type === "timeZoneName")?.value || "GMT+1";
  const off = /^GMT([+-])(\d{1,2})(?::(\d{2}))?$/.exec(zone);
  const offset = off ? (off[1] === "-" ? -1 : 1) * (Number(off[2]) * 60 + Number(off[3] || 0)) : 60;
  return wall - offset * 60000;
}

function resolveBestRecord(state, stationItem) {
  const stateObj = asObject(state);
  const ids = stationItem.aliasOf ? [stationItem.aliasOf] : (stationItem.ids || []);
  let best = null;
  let bestTs = -Infinity;

  for (const id of ids) {
    const rec = stateObj[id];
    if (!rec || typeof rec !== "object") continue;
    const ts = measurementTimestamp(rec.ora);
    const score = Number.isFinite(ts) ? ts : -Infinity;
    if (!best || score > bestTs) {
      best = { id, rec };
      bestTs = score;
    }
  }
  return best;
}

function formatHydrometerOutput(stationItem, resolved, customThresholds = {}, nameOverrides = {}) {
  const displayName = nameOverrides[stationNameKey(stationItem.n)] || nameOverrides[stationNameKey(resolved?.rec?.nome)] || displayStationName(stationItem.n, nameOverrides);
  const lines = ["📍 <b>" + htmlEscape(displayName) + "</b>"];
  if (stationItem.river) lines.push("🌊 Corso d'acqua: <b>" + htmlEscape(stationItem.river) + "</b>");
  else lines.push("📂 Categoria: <b>" + htmlEscape(stationItem.cat) + "</b>");

  if (!resolved || !resolved.rec) {
    lines.push("📏 Livello idrometrico: <i>dato non presente nell'archivio corrente</i>");
    return lines.join("\n");
  }

  const r = resolved.rec;
  const valNum = Number(r.val);
  const valStr = (r.val !== undefined && r.val !== null && Number.isFinite(valNum))
    ? valNum.toFixed(2) + " m"
    : htmlEscape(String(r.val ?? "N.D."));

  lines.push("📏 Livello rilevato: <b>" + valStr + "</b>");
  if (r.sensore) lines.push("📡 Sensore: " + htmlEscape(r.sensore));
  lines.push("🕒 Aggiornamento: " + htmlEscape(r.ora || "orario non disponibile"));

  const lookupName = cleanText((r.nome || "") + " " + (r.corpo_idrico || "")).toLocaleLowerCase("it");
  const menuName = cleanText(stationItem.n).toLocaleLowerCase("it");
  let userTh = null;
  for (const [k, v] of Object.entries(asObject(customThresholds))) {
    const kl = stationNameKey(resolveStationName(k, nameOverrides));
    if (kl === menuName || kl === lookupName || lookupName.includes(kl) || menuName.includes(kl)) {
      userTh = v;
      break;
    }
  }

  const s1 = userTh?.s1 ?? r.s1;
  const s2 = userTh?.s2 ?? r.s2;
  const s3 = userTh?.s3 ?? r.s3;
  const s4 = userTh?.s4 ?? r.s4;
  const s0 = userTh?.s0 ?? r.s0;

  if ([s1, s2, s3, s4, s0].some((x) => x !== null && x !== undefined && x !== "")) {
    lines.push(
      "⚠️ Soglie: S1 " + thresholdText(s1) +
      " | S2 " + thresholdText(s2) +
      " | S3 " + thresholdText(s3) +
      " | S4 " + thresholdText(s4) +
      " | S0 " + thresholdText(s0)
    );
  }
  return lines.join("\n");
}
function getSortedRivers(region) {
  return [...(MENU_TREE[region]?.FIUMI || [])].sort((a, b) =>
    a.c.localeCompare(b.c, "it", { sensitivity: "base" })
  );
}

function getStationByPath(region, catIdx, subIdx, stIdx) {
  const tree = MENU_TREE[region];
  const cat = CAT_ORDER[catIdx];
  if (!tree || !cat) return null;
  if (cat === "FIUMI") {
    const river = getSortedRivers(region)[subIdx];
    if (!river) return null;
    const st = (river.s || [])[stIdx];
    return st ? { ...st, cat, river: river.c } : null;
  } else {
    const st = (tree[cat] || [])[stIdx];
    return st ? { ...st, cat, river: null } : null;
  }
}

async function regionalMenu(env, mode) {
  const titles = {
    status: "📊 Seleziona la regione per lo stato idrometri",
    list: "📋 Seleziona la regione per filtri e soglie",
    add: "➕ Seleziona la regione per aggiungere stazioni",
    remove: "➖ Seleziona la regione per rimuovere filtri",
    threshold: "📏 Seleziona la regione per personalizzare le soglie"
  };
  return {
    text: "<b>" + titles[mode] + "</b>",
    reply_markup: {
      inline_keyboard: [
        [{ text: "REGIONE VENETO", callback_data: "reg:" + mode + ":VEN" }],
        [{ text: "REGIONE AUTONOMA FRIULI VENEZIA GIULIA", callback_data: "reg:" + mode + ":FVG" }],
        [{ text: "✖️ Annulla", callback_data: "menucancel" }]
      ]
    }
  };
}

function categoryMenu(mode, region) {
  const tree = MENU_TREE[region];
  const rows = [];
  CAT_ORDER.forEach((cat, idx) => {
    const list = tree[cat] || [];
    if (!list.length) return;
    const count = cat === "FIUMI"
      ? list.reduce((acc, r) => acc + (r.s?.length || 0), 0)
      : list.length;
    rows.push([{ text: cat + " (" + count + ")", callback_data: "cat:" + mode + ":" + region + ":" + idx + ":0" }]);
  });
  rows.push([
    { text: "⬅️ Regioni", callback_data: "menuback:" + mode },
    { text: "✖️ Annulla", callback_data: "menucancel" }
  ]);
  const header = mode === "threshold" ? "📏 Soglie personalizzate" : "➕ Aggiungi stazione";
  return {
    text: "<b>" + header + " — " + regionLabel(region) + "</b>\nSeleziona la categoria:",
    reply_markup: { inline_keyboard: rows }
  };
}

function riverMenu(mode, region, catIdx, page) {
  const rivers = getSortedRivers(region);
  const size = 10;
  const pages = Math.max(1, Math.ceil(rivers.length / size));
  const p = Math.min(Math.max(0, page), pages - 1);
  const slice = rivers.slice(p * size, (p + 1) * size);

  const rows = [];
  for (let i = 0; i < slice.length; i += 2) {
    const row = [];
    const r1 = slice[i];
    const idx1 = p * size + i;
    row.push({ text: r1.c + " (" + r1.s.length + ")", callback_data: "riv:" + mode + ":" + region + ":" + catIdx + ":" + idx1 + ":0" });
    if (slice[i + 1]) {
      const r2 = slice[i + 1];
      const idx2 = p * size + i + 1;
      row.push({ text: r2.c + " (" + r2.s.length + ")", callback_data: "riv:" + mode + ":" + region + ":" + catIdx + ":" + idx2 + ":0" });
    }
    rows.push(row);
  }

  const nav = [];
  if (p > 0) nav.push({ text: "◀️ Indietro", callback_data: "cat:" + mode + ":" + region + ":" + catIdx + ":" + (p - 1) });
  if (p < pages - 1) nav.push({ text: "Avanti ▶️", callback_data: "cat:" + mode + ":" + region + ":" + catIdx + ":" + (p + 1) });
  if (nav.length) rows.push(nav);

  rows.push([
    { text: "⬅️ Categorie", callback_data: "reg:" + mode + ":" + region },
    { text: "✖️ Annulla", callback_data: "menucancel" }
  ]);

  const header = mode === "threshold" ? "📏 Soglie personalizzate" : "➕ Aggiungi stazione";
  return {
    text: "<b>" + header + " — " + regionLabel(region) + "</b>\nCategoria: <b>FIUMI</b>\nSeleziona il corso d'acqua (" + (p + 1) + "/" + pages + "):",
    reply_markup: { inline_keyboard: rows }
  };
}

async function stationListMenu(mode, region, catIdx, subIdx, page) {
  const nameOverrides = await loadStationNameOverrides();
  const cat = CAT_ORDER[catIdx];
  const isRiver = cat === "FIUMI";
  const riverObj = isRiver ? getSortedRivers(region)[subIdx] : null;
  const stations = isRiver ? (riverObj?.s || []) : (MENU_TREE[region]?.[cat] || []);

  const size = 8;
  const pages = Math.max(1, Math.ceil(stations.length / size));
  const p = Math.min(Math.max(0, page), pages - 1);
  const slice = stations.slice(p * size, (p + 1) * size);

  const rows = slice.map((st, i) => {
    const stIdx = p * size + i;
    const action = mode === "threshold" ? "thsel" : "addsel";
    return [{
      text: displayStationName(st.n, nameOverrides).slice(0, 60),
      callback_data: action + ":" + region + ":" + catIdx + ":" + subIdx + ":" + stIdx
    }];
  });

  const nav = [];
  if (p > 0) {
    nav.push({
      text: "◀️ Indietro",
      callback_data: isRiver
        ? "riv:" + mode + ":" + region + ":" + catIdx + ":" + subIdx + ":" + (p - 1)
        : "cat:" + mode + ":" + region + ":" + catIdx + ":" + (p - 1)
    });
  }
  if (p < pages - 1) {
    nav.push({
      text: "Avanti ▶️",
      callback_data: isRiver
        ? "riv:" + mode + ":" + region + ":" + catIdx + ":" + subIdx + ":" + (p + 1)
        : "cat:" + mode + ":" + region + ":" + catIdx + ":" + (p + 1)
    });
  }
  if (nav.length) rows.push(nav);

  const backBtn = isRiver
    ? { text: "⬅️ Corsi d'acqua", callback_data: "cat:" + mode + ":" + region + ":" + catIdx + ":" + Math.floor(subIdx / 10) }
    : { text: "⬅️ Categorie", callback_data: "reg:" + mode + ":" + region };

  rows.push([backBtn, { text: "✖️ Annulla", callback_data: "menucancel" }]);

  const header = mode === "threshold" ? "📏 Soglie personalizzate" : "➕ Aggiungi stazione";
  const subTitle = isRiver ? "Corso d'acqua: <b>" + htmlEscape(riverObj?.c || "") + "</b>" : "Categoria: <b>" + htmlEscape(cat) + "</b>";

  return {
    text: "<b>" + header + " — " + regionLabel(region) + "</b>\n" + subTitle + "\nSeleziona la stazione (" + (p + 1) + "/" + pages + "):",
    reply_markup: { inline_keyboard: rows }
  };
}
function portalBasinMenu(prefs) {
  const selected = new Set(Array.isArray(prefs.portal_bacini) ? prefs.portal_bacini.map(Number) : []);
  const rows = PORTAL_BASINS.map((basin) => [{
    text: (selected.has(basin.id) ? "☑️ " : "⬜ ") + basin.name,
    callback_data: "pb:toggle:" + basin.id
  }]);
  rows.push([{ text: "✅ Fine", callback_data: "pb:done" }]);
  return {
    text: "<b>🔔 Notifiche CO — scelta bacini</b>\nSeleziona o deseleziona i bacini. Riceverai segnalazioni validate e allarmi soltanto per quelli selezionati.\n\nAttivi: " + (selected.size ? PORTAL_BASINS.filter((b) => selected.has(b.id)).map((b) => b.name).join(", ") : "nessuno"),
    reply_markup: { inline_keyboard: rows }
  };
}

async function menuCallback(env, data, prefs) {
  if (data === "pb:done") return { text: "Preferenze bacini salvate.", reply_markup: null };
  const portalToggle = /^pb:toggle:(\d+)$/.exec(data);
  if (portalToggle) {
    const basinId = Number(portalToggle[1]);
    if (!PORTAL_BASINS.some((b) => b.id === basinId)) return { text: "Bacino non riconosciuto.", reply_markup: null };
    const selected = new Set(Array.isArray(prefs.portal_bacini) ? prefs.portal_bacini.map(Number) : []);
    if (selected.has(basinId)) selected.delete(basinId); else selected.add(basinId);
    prefs.portal_bacini = [...selected].sort((a, b) => a - b);
    return portalBasinMenu(prefs);
  }
  if (data === "menucancel") {
    prefs.pending_cmd = "";
    prefs.pending_staz = "";
    return { text: "Operazione annullata.", reply_markup: null };
  }

  const backMatch = /^menuback:(status|list|add|remove|threshold)$/.exec(data);
  if (backMatch) return regionalMenu(env, backMatch[1]);

  const regMatch = /^reg:(status|list|add|remove|threshold):(VEN|FVG)$/.exec(data);
  if (regMatch) {
    const [, mode, region] = regMatch;
    if (mode === "status") return { text: await regionalStatus(env, prefs, region), reply_markup: null };
    if (mode === "list") return { text: await regionalList(env, prefs, region), reply_markup: null };
    if (mode === "remove") return await removeMenu(env, prefs, region, 0);
    return categoryMenu(mode, region);
  }

  const catMatch = /^cat:(add|threshold):(VEN|FVG):(\d+):(\d+)$/.exec(data);
  if (catMatch) {
    const [, mode, region, catStr, pageStr] = catMatch;
    const catIdx = Number(catStr);
    const page = Number(pageStr);
    if (CAT_ORDER[catIdx] === "FIUMI") return riverMenu(mode, region, catIdx, page);
    return stationListMenu(mode, region, catIdx, 0, page);
  }

  const rivMatch = /^riv:(add|threshold):(VEN|FVG):(\d+):(\d+):(\d+)$/.exec(data);
  if (rivMatch) {
    const [, mode, region, catStr, subStr, pageStr] = rivMatch;
    return stationListMenu(mode, region, Number(catStr), Number(subStr), Number(pageStr));
  }

  const addMatch = /^addsel:(VEN|FVG):(\d+):(\d+):(\d+)$/.exec(data);
  if (addMatch) {
    const [, region, catStr, subStr, stStr] = addMatch;
    const stItem = getStationByPath(region, Number(catStr), Number(subStr), Number(stStr));
    if (!stItem) return { text: "Stazione non trovata nel catalogo.", reply_markup: null };

    const state = await readJson(env, "state", {});
    const resolved = resolveBestRecord(state, stItem);
    const filterName = cleanText(stItem.n);

    prefs.filtri = Array.isArray(prefs.filtri) ? prefs.filtri : [];
    if (!prefs.filtri.some((x) => cleanText(x).toLocaleLowerCase("it") === filterName.toLocaleLowerCase("it"))) {
      prefs.filtri.push(filterName);
    }

    const nameOverrides = await loadStationNameOverrides();
    const hydroDetails = formatHydrometerOutput(stItem, resolved, prefs.soglie_manuali, nameOverrides);
    return {
      text: "✅ <b>Stazione aggiunta al monitoraggio</b>\n\n" + hydroDetails,
      reply_markup: null
    };
  }

  const thMatch = /^thsel:(VEN|FVG):(\d+):(\d+):(\d+)$/.exec(data);
  if (thMatch) {
    const [, region, catStr, subStr, stStr] = thMatch;
    const stItem = getStationByPath(region, Number(catStr), Number(subStr), Number(stStr));
    if (!stItem) return { text: "Stazione non trovata nel catalogo.", reply_markup: null };

    const state = await readJson(env, "state", {});
    const resolved = resolveBestRecord(state, stItem);
    const targetName = cleanText(stItem.n);

    prefs.pending_cmd = "soglia_valori";
    prefs.pending_staz = targetName;

    const nameOverrides = await loadStationNameOverrides();
    const hydroDetails = formatHydrometerOutput(stItem, resolved, prefs.soglie_manuali, nameOverrides);
    return {
      text:
        "📏 <b>Impostazione soglie idrometriche</b>\n\n" +
        hydroDetails +
        "\n\nInserisci le 5 soglie nell'ordine <code>S1 S2 S3 S4 S0</code> (es. <code>1.20 1.80 2.30 2.80 0.90</code>).\n" +
        "S0 è la soglia di rientro e deve essere inferiore a S1. Usa <code>-</code> per lasciare invariata una soglia e <code>default</code> per ripristinarla.",
      reply_markup: null
    };
  }

  const rp = /^removepage:(VEN|FVG):(\d+)$/.exec(data);
  if (rp) return removeMenu(env, prefs, rp[1], Number(rp[2]));

  const rm = /^rmfilter:(\d+)$/.exec(data);
  if (rm) {
    const i = Number(rm[1]);
    if (!Number.isInteger(i) || i < 0 || i >= (prefs.filtri || []).length) {
      return { text: "Filtro non più disponibile.", reply_markup: null };
    }
    const gone = prefs.filtri.splice(i, 1)[0];
    const nameOverrides = await loadStationNameOverrides();
    return { text: "🗑️ Filtro rimosso: <b>" + htmlEscape(displayStationName(gone, nameOverrides)) + "</b>.", reply_markup: null };
  }

  return { text: "Selezione non riconosciuta. Usa /help.", reply_markup: null };
}
async function removeMenu(env, prefs, region, page) {
  const state = await readJson(env, "state", {});
  const nameOverrides = await loadStationNameOverrides();
  const regionStations = getAllStationsForRegion(region);

  const entries = (prefs.filtri || []).map((v, i) => ({ v: String(v), i })).filter((x) => {
    const needle = stationNameKey(resolveStationName(x.v, nameOverrides));
    return regionStations.some((st) => {
      if (cleanText(st.n).toLocaleLowerCase("it").includes(needle)) return true;
      const res = resolveBestRecord(state, st);
      if (!res?.rec) return false;
      const hay = cleanText([res.rec.nome || "", res.rec.corpo_idrico || "", res.rec.sensore || ""].join(" ")).toLocaleLowerCase("it");
      return hay.includes(needle);
    });
  });

  const size = 8;
  const pages = Math.max(1, Math.ceil(entries.length / size));
  const p = Math.min(Math.max(0, page), pages - 1);
  const items = entries.slice(p * size, (p + 1) * size);

  if (!entries.length) {
    return {
      text: "Nessun filtro attivo per " + regionLabel(region) + ".",
      reply_markup: { inline_keyboard: [[{ text: "⬅️ Regioni", callback_data: "menuback:remove" }]] }
    };
  }

  const rows = items.map((x) => [{ text: displayFilterStationName(x.v, regionStations, state, nameOverrides).slice(0, 58), callback_data: "rmfilter:" + x.i }]);
  const nav = [];
  if (p > 0) nav.push({ text: "◀️ Indietro", callback_data: "removepage:" + region + ":" + (p - 1) });
  if (p < pages - 1) nav.push({ text: "Avanti ▶️", callback_data: "removepage:" + region + ":" + (p + 1) });
  if (nav.length) rows.push(nav);
  rows.push([
    { text: "⬅️ Regioni", callback_data: "menuback:remove" },
    { text: "✖️ Annulla", callback_data: "menucancel" }
  ]);

  return {
    text: "<b>➖ Filtri attivi — " + regionLabel(region) + "</b>\nScegli il filtro da rimuovere (" + (p + 1) + "/" + pages + "):",
    reply_markup: { inline_keyboard: rows }
  };
}

async function regionalStatus(env, prefs, region) {
  const nameOverrides = await loadStationNameOverrides();
  const state = await readJson(env, "state", {});
  const stations = getAllStationsForRegion(region);
  const filters = (prefs.filtri || []).map((f) => stationNameKey(resolveStationName(f, nameOverrides))).filter(Boolean);
  const custom = asObject(prefs.soglie_manuali);

  const seenIds = new Set();
  const matched = [];

  for (const st of stations) {
    const resolved = resolveBestRecord(state, st);
    if (!resolved || !resolved.rec) continue;
    if (seenIds.has(resolved.id)) continue;

    const r = resolved.rec;
    const hay = cleanText([st.n, st.river || "", r.nome || "", r.corpo_idrico || ""].join(" ")).toLocaleLowerCase("it");
    if (prefs.monitor_nessuna === true || (filters.length && !filters.some((f) => hay.includes(f)))) continue;

    seenIds.add(resolved.id);
    matched.push({ st, resolved });
  }

  matched.sort((a, b) => a.st.n.localeCompare(b.st.n, "it"));

  // Calcola un unico stato per corso d'acqua: tutte le sue stazioni
  // mostrano il colore della soglia più alta raggiunta da una di esse.
  const riverLevels = new Map();
  for (const { st, resolved } of matched) {
    const r = resolved.rec;
    const valNum = Number(r.val);
    const menuName = cleanText(st.n).toLocaleLowerCase("it");
    const recName = cleanText(r.nome || "").toLocaleLowerCase("it");
    let userTh = null;
    for (const [k, v] of Object.entries(custom)) {
      const kl = cleanText(k).toLocaleLowerCase("it");
      if (kl === menuName || kl === recName || recName.includes(kl)) { userTh = v; break; }
    }
    const s1 = userTh?.s1 ?? r.s1;
    const s2 = userTh?.s2 ?? r.s2;
    const s3 = userTh?.s3 ?? r.s3;
    let level = 0;
    if (Number.isFinite(valNum)) {
      if (s3 !== null && s3 !== undefined && s3 !== "" && Number.isFinite(Number(s3)) && valNum >= Number(s3)) level = 2;
      else if (s2 !== null && s2 !== undefined && s2 !== "" && Number.isFinite(Number(s2)) && valNum >= Number(s2)) level = 2;
      else if (s1 !== null && s1 !== undefined && s1 !== "" && Number.isFinite(Number(s1)) && valNum >= Number(s1)) level = 1;
    }
    const riverKey = cleanText(st.river || st.n).toLocaleLowerCase("it");
    riverLevels.set(riverKey, Math.max(riverLevels.get(riverKey) || 0, level));
  }

  const rows = matched.slice(0, 90).map(({ st, resolved }) => {
    const r = resolved.rec;
    const valNum = Number(r.val);
    const valStr = (r.val !== undefined && r.val !== null && Number.isFinite(valNum))
      ? valNum.toFixed(2) + " m"
      : htmlEscape(String(r.val ?? "N.D."));
    const riverKey = cleanText(st.river || st.n).toLocaleLowerCase("it");
    const riverLevel = riverLevels.get(riverKey) || 0;
    const icon = riverLevel >= 2 ? "🔴" : riverLevel === 1 ? "🟡" : "🟢";

    const riverTag = st.river ? " (" + htmlEscape(st.river) + ")" : "";
    const timestamp = measurementTimestamp(r.ora);
    const acquisition = Number.isFinite(timestamp)
      ? new Intl.DateTimeFormat("it-IT", {
          timeZone: "Europe/Rome", day: "2-digit", month: "2-digit",
          year: "2-digit", hour: "2-digit", minute: "2-digit",
          second: "2-digit", hourCycle: "h23"
        }).format(new Date(timestamp)).replace(",", " ore")
      : "Acquisizione non disponibile";
    return "• " + icon + " <b>" + htmlEscape(nameOverrides[stationNameKey(st.n)] || nameOverrides[stationNameKey(r.nome)] || displayStationName(st.n, nameOverrides)) + "</b>" + riverTag + ": <b>" + valStr + "</b> — " + htmlEscape(acquisition.startsWith("Acquisizione") ? acquisition : "Acquisizione del " + acquisition);
  });

  const extra = matched.length > 90 ? "\n\n<i>Mostrate le prime 90 stazioni su " + matched.length + ". Usa /aggiungi per filtrare.</i>" : "";
  return (
    "<b>📊 Stato idrometri — " + regionLabel(region) + "</b>\n" +
    "<i>Ultime misure archiviate, non in tempo reale; il simbolo non indica sicurezza.</i>\n\n" +
    (rows.join("\n\n") || "Nessuna misura corrisponde ai filtri attivi.") +
    extra
  );
}

async function regionalList(env, prefs, region) {
  const nameOverrides = await loadStationNameOverrides();
  const state = await readJson(env, "state", {});
  const stations = getAllStationsForRegion(region);
  const filters = prefs.filtri || [];
  const monitorNone = prefs.monitor_nessuna === true;
  const custom = asObject(prefs.soglie_manuali);

  const lines = [
    "<b>📋 Elenco — " + regionLabel(region) + "</b>",
    "Stazioni in catalogo: <b>" + stations.length + "</b>",
    "Filtri attivi: " + (monitorNone ? "nessuno (monitoraggio disattivato)" : filters.length ? filters.map((x) => htmlEscape(displayFilterStationName(x, stations, state, nameOverrides))).join(", ") : "nessuno (tutte le stazioni)")
  ];

  const overrides = Object.entries(custom).filter(([k]) => {
    const kl = cleanText(k).toLocaleLowerCase("it");
    return stations.some((st) => {
      if (cleanText(st.n).toLocaleLowerCase("it").includes(kl) || kl.includes(cleanText(st.n).toLocaleLowerCase("it"))) return true;
      const res = resolveBestRecord(state, st);
      return res?.rec?.nome && cleanText(res.rec.nome).toLocaleLowerCase("it").includes(kl);
    });
  });

  lines.push(
    overrides.length
      ? "<b>Soglie personalizzate:</b>\n" +
        overrides
          .map(([k, v]) =>
            "• <b>" + htmlEscape(displayFilterStationName(k, stations, state, nameOverrides)) + "</b>: S1 " + thresholdText(v?.s1 ?? v) +
            ", S2 " + thresholdText(v?.s2) +
            ", S3 " + thresholdText(v?.s3) +
            ", S4 " + thresholdText(v?.s4) +
            ", S0 (rientro) " + thresholdText(v?.s0)
          )
          .join("\n")
      : "Soglie personalizzate: nessuna."
  );
  const testBanner = testMode ? lines.shift() : "";
  const header = lines.splice(0, 2).join("\n\n");
  return [testBanner, header, ...lines].filter(Boolean).join("\n\n");
}
/* ELABORAZIONE COMANDI TESTUALI */
async function processText(env, text, prefs) {
  const replies = [];
  const nameOverrides = await loadStationNameOverrides();
  const filters = Array.isArray(prefs.filtri) ? prefs.filtri : (prefs.filtri = []);
  filters.splice(0, filters.length, ...filters.map((value) => resolveStationName(value, nameOverrides)));
  const custom = {};
  for (const [key, value] of Object.entries(asObject(prefs.soglie_manuali))) {
    custom[resolveStationName(key, nameOverrides)] = value;
  }
  prefs.soglie_manuali = custom;
  let pending = prefs.pending_cmd || "";
  let pendingStation = prefs.pending_staz || "";

  if (text === "/annulla") {
    prefs.pending_cmd = "";
    prefs.pending_staz = "";
    return ["Operazione annullata."];
  }
  if (!text.startsWith("/") && pending === "aggiungi") {
    const canonical = resolveStationName(text, nameOverrides);
    if (!filters.some((x) => stationNameKey(x) === stationNameKey(canonical))) {
      filters.push(canonical);
      prefs.monitor_nessuna = false;
      replies.push("Filtro aggiunto: <b>" + htmlEscape(displayStationName(canonical, nameOverrides)) + "</b>.");
    } else replies.push("Filtro già presente.");
    pending = "";
    prefs.pending_cmd = pending;
    return replies;
  }
  if (!text.startsWith("/") && pending === "rimuovi") {
    const canonical = resolveStationName(text, nameOverrides);
    const next = filters.filter((x) => stationNameKey(x) !== stationNameKey(canonical));
    if (next.length < filters.length) {
      prefs.filtri = next;
      replies.push("Filtro rimosso: <b>" + htmlEscape(displayStationName(canonical, nameOverrides)) + "</b>.");
    } else replies.push("Filtro non trovato.");
    pending = "";
    prefs.pending_cmd = pending;
    return replies;
  }
  if (!text.startsWith("/") && pending === "soglia_valori") {
    const values = parseThresholds(text);
    if (!values) {
      replies.push("Formato non valido. Inserisci <code>S1 S2 S3 S4 S0</code>, ad es. <code>1.20 1.80 2.30 2.80 0.90</code>. S1-S4 devono essere crescenti e S0 deve essere inferiore a S1.");
    } else {
      const targetName = resolveStationName(pendingStation || "stazione", nameOverrides);
      setOverrides(custom, targetName, values);
      const updated = custom[targetName];
      pending = "";
      pendingStation = "";
      replies.push(
        "✅ Soglie aggiornate per <b>" + htmlEscape(displayStationName(targetName, nameOverrides)) + "</b>:\n" +
        (updated
          ? "S1 " + thresholdText(updated.s1) + " | S2 " + thresholdText(updated.s2) + " | S3 " + thresholdText(updated.s3) + " | S4 " + thresholdText(updated.s4) + " | S0 " + thresholdText(updated.s0)
          : "Ripristinate ai valori di default.")
      );
    }
    prefs.pending_cmd = pending;
    prefs.pending_staz = pendingStation;
    return replies;
  }
  if (!text.startsWith("/")) return replies;

  const parts = text.split(/\s+/);
  const command = parts.shift().toLowerCase().split("@")[0];
  const argument = parts.join(" ").trim();

  if (command === "/start" || command === "/help") {
    prefs.pending_cmd = "";
    prefs.pending_staz = "";
    replies.push(helpText());
  } else if (command === "/bacini") {
    pending = "";
    prefs.pending_cmd = "";
    replies.push(portalBasinMenu(prefs));
  } else if (command === "/aggiungi") {
    if (!argument) {
      pending = "";
      replies.push(await regionalMenu(env, "add"));
    } else {
      const canonical = resolveStationName(argument, nameOverrides);
      if (filters.some((x) => stationNameKey(x) === stationNameKey(canonical))) {
        replies.push("Filtro già presente.");
      } else {
        filters.push(canonical);
        prefs.monitor_nessuna = false;
        replies.push("Aggiunto: <b>" + htmlEscape(displayStationName(canonical, nameOverrides)) + "</b>.");
      }
    }
  } else if (command === "/rimuovi") {
    const canonical = resolveStationName(argument, nameOverrides);
    const next = filters.filter((x) => stationNameKey(x) !== stationNameKey(canonical));
    if (!argument) {
      pending = "";
      replies.push(await regionalMenu(env, "remove"));
    } else if (next.length === filters.length) {
      replies.push("Filtro non trovato.");
    } else {
      prefs.filtri = next;
      replies.push("Rimosso: <b>" + htmlEscape(displayStationName(canonical, nameOverrides)) + "</b>.");
    }
  } else if (command === "/aggiungitutte" || command === "/tutte") {
    prefs.filtri = [];
    prefs.monitor_nessuna = false;
    replies.push("🌍 Monitoraggio attivato per tutte le stazioni Veneto e Friuli Venezia Giulia.");
  } else if (command === "/rimuovitutte") {
    prefs.filtri = [];
    prefs.monitor_nessuna = true;
    prefs.pending_cmd = "";
    prefs.pending_staz = "";
    replies.push("⏸️ Monitoraggio disattivato per tutte le stazioni. Lo storico e le soglie personalizzate restano conservati.");
  } else if (command === "/soglia") {
    const tokens = argument.split(/\s+/).filter(Boolean);
    let parsed = null;

    if (tokens.length >= 4) {
      const counts = new Array(5, 4, 3);
      for (const count of counts) {
        if (tokens.length <= count) continue;
        const candidate = parseThresholds(tokens.slice(-count).join(" "));
        const stationCandidate = tokens.slice(0, -count).join(" ").trim();
        if (candidate && stationCandidate) {
          parsed = { station: resolveStationName(stationCandidate, nameOverrides), values: candidate };
          break;
        }
      }
    }

    if (parsed) {
      setOverrides(custom, parsed.station, parsed.values);
      replies.push("Soglie aggiornate per <b>" + htmlEscape(displayStationName(parsed.station, nameOverrides)) + "</b>.");
    } else if (argument) {
      pending = "soglia_valori";
      pendingStation = resolveStationName(argument, nameOverrides);
      replies.push("Per <b>" + htmlEscape(displayStationName(pendingStation, nameOverrides)) + "</b> inserisci <code>S1 S2 S3 S4 S0</code>, ad es. <code>1.20 1.80 2.30 2.80 0.90</code>. S0 è il rientro e deve essere inferiore a S1.");
    } else {
      pending = "";
      replies.push(await regionalMenu(env, "threshold"));
    }
  } else if (command === "/lista") {
    replies.push(await regionalMenu(env, "list"));
  } else if (command === "/stato") {
    replies.push(await regionalMenu(env, "status"));
  } else {
    replies.push("Comando non riconosciuto. Usa /help.");
  }

  prefs.pending_cmd = pending;
  prefs.pending_staz = pendingStation;
  return replies;
}

async function processAdminCommand(env, text, userId) {
  const rawText = String(text ?? "").trim();
  const parts = rawText.split(/\s+/), command = parts[0].toLowerCase(), target = parts[1] || "";
  if (command === "/invia") {
    const match = rawText.match(/^\/invia(?:@\w+)?(?:[ \t]+([\s\S]*)|[\r\n]+([\s\S]*))?$/i);
    const message = String(match?.[1] ?? match?.[2] ?? "").trim();
    if (!message) return "Uso: /invia <testo>\nInvia il testo indicato a tutti gli utenti autorizzati.";
    const users = await listUsers(env);
    let sent = 0, failed = 0;
    for (const recipientId of users) {
      try {
        // Testo letterale: nessuna interpretazione di tag HTML o entità.
        await sendTelegram(env, recipientId, message, null, null);
        sent++;
      } catch (error) {
        failed++;
        console.error("Invio messaggio amministrativo non riuscito per " + recipientId + ":", error?.message || error);
      }
    }
    return "Messaggio inviato: " + sent + " su " + users.length +
      " utenti autorizzati; " + failed + " invii non riusciti.";
  }
  if (command === "/utenti") {
    const users = await listUsers(env);
    return "Utenti autorizzati (" + users.length + "):\n" + users.map((x) => "• <code>" + x + "</code>" + (adminIds(env).has(x) ? " (admin)" : "")).join("\n");
  }
  if (command === "/autorizza" && validTelegramId(target)) {
    await authorize(env, target);
    return "Utente <code>" + target + "</code> autorizzato.";
  }
  if (command === "/revoca" && validTelegramId(target)) {
    if (!await revoke(env, target)) return "L'amministratore iniziale non può essere revocato.";
    return "Accesso revocato per <code>" + target + "</code>.";
  }
  if (command === "/testsegnalazione") {
    const pending = await readJson(env, "portal_signal_test_request", null);
    if (pending && Date.now() - Number(pending.created_at || 0) < 15 * 60 * 1000) {
      return "È già in corso una richiesta /testsegnalazione. Attendi il prossimo polling CO.";
    }
    const request = { request_id: Date.now().toString(36) + "-" + String(userId), created_at: Date.now() };
    await writeJson(env, "portal_signal_test_request", request);
    return "🧪 Test segnalazione richiesto. Al prossimo polling CO verrà scelta la segnalazione reale più recente e inviata a tutti gli utenti autorizzati, indipendentemente dai filtri bacino. Il messaggio sarà contrassegnato come TEST e non modificherà la deduplicazione.";
  }
  if (command === "/testallerta") {
    const users = await listUsers(env);
    const stamp = new Intl.DateTimeFormat("it-IT", {
      timeZone: "Europe/Rome", day: "2-digit", month: "2-digit",
      year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23"
    }).format(new Date()).replace(",", " ore");
    const testMessage =
      "🧪 <b>MESSAGGIO DI TEST — NON È UN'ALLERTA REALE</b>\n\n" +
      "📍 <i>Stazione:</i>\n<b>Idrometro di prova</b>\n\n" +
      "🕗 <i>Rilevamento del</i> <b>" + htmlEscape(stamp) + "</b>\n\n" +
      "🏛️ <i>Regione:</i> <b>Veneto / FVG (esempio)</b>\n\n" +
      "🟡 <i>Allertamento Criticità:</i> <b>Codice giallo</b>\n\n" +
      "🚨 <i>Fase operativa:</i> <b>Attenzione</b>\n\n" +
      "🌊 <i>Fiume:</i> <b>Corso d'acqua di prova</b>\n\n" +
      "⚠️ <i>Prima soglia di guardia:</i> <b>1.20</b>\n\n" +
      "❗ <i>Livello rilevato:</i> <b>1.25 m</b>\n\n" +
      "📉 <i>Tendenza rilevata:</i> - <b>+ 0.15 m</b>\n\n" +
      "♒ <i>Portata:</i> <b>23.0 m³/s</b>\n\n" +
      "<i>Tutti i dati sono fittizi e servono esclusivamente a verificare la ricezione e la formattazione del messaggio.</i>";
    let sent = 0, failed = 0;
    for (const userId of users) {
      try {
        await sendTelegram(env, userId, testMessage);
        sent++;
      } catch (error) {
        failed++;
        console.error("Invio test allerta non riuscito per " + userId + ":", error?.message || error);
      }
    }
    return "Test allerta completato: " + sent + " messaggi inviati su " + users.length +
      " utenti autorizzati; " + failed + " invii non riusciti. Nessuno stato o soglia è stato modificato.";
  }
  const testPhases = {
    "/testordinaria": { phase: "Ordinaria", code: "Codice verde", emoji: "🟢", levelText: "0.80 m", trend: "+ 0.02 m", flow: "8.0 m³/s", threshold: "1.20" },
    "/testordinariatutti": { phase: "Ordinaria", code: "Codice verde", emoji: "🟢", levelText: "0.80 m", trend: "+ 0.02 m", flow: "8.0 m³/s", threshold: "1.20" },
    "/testattenzione": { phase: "Attenzione", code: "Codice giallo", emoji: "🟡", levelText: "1.25 m", trend: "+ 0.15 m", flow: "23.0 m³/s", threshold: "1.20" },
    "/testattenzionetutti": { phase: "Attenzione", code: "Codice giallo", emoji: "🟡", levelText: "1.25 m", trend: "+ 0.15 m", flow: "23.0 m³/s", threshold: "1.20" },
    "/testpreallarme": { phase: "Preallarme", code: "Codice arancione", emoji: "🟠", levelText: "1.95 m", trend: "+ 0.25 m", flow: "38.0 m³/s", threshold: "1.80" },
    "/testpreallarmetutti": { phase: "Preallarme", code: "Codice arancione", emoji: "🟠", levelText: "1.95 m", trend: "+ 0.25 m", flow: "38.0 m³/s", threshold: "1.80" },
    "/testallarme": { phase: "Allarme", code: "Codice rosso", emoji: "🔴", levelText: "2.45 m", trend: "+ 0.30 m", flow: "52.0 m³/s", threshold: "2.30" },
    "/testallarmetutti": { phase: "Allarme", code: "Codice rosso", emoji: "🔴", levelText: "2.45 m", trend: "+ 0.30 m", flow: "52.0 m³/s", threshold: "2.30" },
    "/testemergenza": { phase: "Emergenza in corso", code: "Codice rosso", emoji: "🔴", levelText: "2.95 m", trend: "+ 0.35 m", flow: "68.0 m³/s", threshold: "2.80" },
    "/testemergenzatutti": { phase: "Emergenza in corso", code: "Codice rosso", emoji: "🔴", levelText: "2.95 m", trend: "+ 0.35 m", flow: "68.0 m³/s", threshold: "2.80" }
  };
  if (testPhases[command]) {
    const phase = testPhases[command];
    const stamp = new Intl.DateTimeFormat("it-IT", {
      timeZone: "Europe/Rome", day: "2-digit", month: "2-digit",
      year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23"
    }).format(new Date()).replace(",", " ore");
    const testMessage =
      "🧪 <b>MESSAGGIO DI TEST — NON È UN'ALLERTA REALE</b>\n\n" +
      "📍 <i>Stazione:</i>\n<b>Idrometro di prova</b>\n\n" +
      "🕗 <i>Rilevamento del</i> <b>" + htmlEscape(stamp) + "</b>\n\n" +
      "🏛️ <i>Regione:</i> <b>Veneto / FVG (esempio)</b>\n\n" +
      phase.emoji + " <i>Allertamento Criticità:</i> <b>" + phase.code + "</b>\n\n" +
      "🚨 <i>Fase operativa:</i> <b>" + phase.phase + "</b>\n\n" +
      "🌊 <i>Fiume:</i> <b>Corso d'acqua di prova</b>\n\n" +
      (phase.phase === "Emergenza in corso" ? "⚠️ <i>Possibile esondazione in corso</i>\n\n" : "⚠️ <i>Soglia di riferimento:</i> <b>" + phase.threshold + " m</b>\n\n") +
      "❗ <i>Livello rilevato:</i> <b>" + phase.levelText + "</b>\n\n" +
      "📉 <i>Tendenza rilevata:</i> <b>" + phase.trend + "</b>\n\n" +
      "♒ <i>Portata:</i> <b>" + phase.flow + "</b>" +
      "\n\n<i>Tutti i dati sono fittizi e servono esclusivamente a verificare la ricezione e la formattazione del messaggio.</i>";
    if (!command.endsWith("tutti")) {
      await sendTelegram(env, userId, testMessage);
      return "Test " + phase.phase.toLowerCase() + " inviato soltanto a te. Nessuno stato o soglia è stato modificato.";
    }
    const users = await listUsers(env);
    let sent = 0, failed = 0;
    for (const recipientId of users) {
      try {
        await sendTelegram(env, recipientId, testMessage);
        sent++;
      } catch (error) {
        failed++;
        console.error("Invio test " + phase.phase + " non riuscito per " + recipientId + ":", error?.message || error);
      }
    }
    return "Test " + phase.phase.toLowerCase() + " completato: " + sent + " messaggi inviati su " + users.length +
      " utenti autorizzati; " + failed + " invii non riusciti. Nessuno stato o soglia è stato modificato.";
  }
  return "Comandi admin: /invia testo, /autorizza ID, /revoca ID, /utenti, /testallerta e i dieci comandi /test... delle cinque fasi.";
}
async function handleTelegram(request, env) {
  const supplied = request.headers.get("x-telegram-bot-api-secret-token") || "";
  if (!env.WEBHOOK_SECRET || supplied !== env.WEBHOOK_SECRET) return jsonResponse({ ok: false, error: "Webhook non autorizzato" }, 403);
  const update = await request.json(), message = update.message, callback = update.callback_query;
  const from = message?.from || callback?.from, chat = message?.chat || callback?.message?.chat;
  const id = String(from?.id ?? "");

  if (!validTelegramId(id) || chat?.type !== "private" || String(chat.id) !== id) {
    if (callback?.id) await answerCallback(env, callback.id, "Sono ammesse solo chat private.");
    return jsonResponse({ ok: true, ignored: true });
  }

  if (!await isAuthorized(env, id)) {
    if (callback?.id) {
      await answerCallback(env, callback.id, "Utente non autorizzato");
    } else if (message?.text?.startsWith("/start")) {
      try {
        await notifyAccessRequest(env, from);
      } catch (error) {
        console.error("Errore nella gestione della richiesta di accesso:", error?.stack || error);
      }
      await sendTelegram(env, chat.id, "Accesso non autorizzato. Contatta l'amministratore per richiedere l'abilitazione.");
    }
    return jsonResponse({ ok: true, unauthorized: true });
  }

  const prefs = await getPrefs(env, id), updateId = Number(update.update_id || 0);
  if (updateId && updateId <= Number(prefs.last_update_id || 0)) {
    if (callback?.id) await answerCallback(env, callback.id);
    return jsonResponse({ ok: true, duplicate: true });
  }

  if (callback) {
    const reply = await menuCallback(env, cleanText(callback.data || ""), prefs);
    if (updateId) prefs.last_update_id = updateId;
    await savePrefs(env, id, prefs);
    await answerCallback(env, callback.id);
    await sendTelegram(env, chat.id, reply.text, reply.reply_markup);
    return jsonResponse({ ok: true });
  }

  const rawText = String(message?.text ?? "").trim();
  const text = cleanText(rawText);
  if (!text) return jsonResponse({ ok: true, ignored: true });
  const replies = adminIds(env).has(id) && /^\/(invia|autorizza|revoca|utenti|testallerta|testsegnalazione|testordinaria|testordinariatutti|testattenzione|testattenzionetutti|testpreallarme|testpreallarmetutti|testallarme|testallarmetutti|testemergenza|testemergenzatutti)(?:\s|$)/i.test(text)
    ? [await processAdminCommand(env, rawText, id)] : await processText(env, text, prefs);

  if (updateId) prefs.last_update_id = updateId;
  await savePrefs(env, id, prefs);
  for (const reply of replies) {
    if (typeof reply === "string") await sendTelegram(env, chat.id, reply);
    else if (reply && typeof reply === "object") await sendTelegram(env, chat.id, reply.text, reply.reply_markup || null);
  }
  return jsonResponse({ ok: true });
}

async function requireSyncAuth(request, env) {
  return Boolean(env.SYNC_SECRET) && (request.headers.get("authorization") || "") === "Bearer " + env.SYNC_SECRET;
}
async function registerWebhook(request, env) {
  if (!await requireSyncAuth(request, env)) return jsonResponse({ ok: false, error: "Non autorizzato" }, 401);
  if (!env.TELEGRAM_TOKEN || !env.WEBHOOK_SECRET) return jsonResponse({ ok: false, error: "Segreti Telegram mancanti" }, 500);
  const webhookUrl = new URL(request.url).origin + "/telegram";
  const endpoint = "https://" + "api.telegram.org/bot" + env.TELEGRAM_TOKEN + "/setWebhook";
  const response = await fetch(endpoint, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ url: webhookUrl, secret_token: env.WEBHOOK_SECRET, allowed_updates: ["message", "callback_query"], drop_pending_updates: false }),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !result.ok) return jsonResponse({ ok: false, telegram: result }, 502);
  return jsonResponse({ ok: true, webhook_url: webhookUrl });
}

async function dispatchPortalNotifications(env, events) {
  const users = await listUsers(env);
  // Geocodifica soltanto segnalazioni nuove per almeno un destinatario.
  const eligible = new Set();
  for (const userId of users) {
    const prefs = await getPrefs(env, userId);
    const selected = new Set(Array.isArray(prefs.portal_bacini) ? prefs.portal_bacini.map(Number) : []);
    if (!selected.size) continue;
    const seen = new Set((await readJson(env, "portal_notified:" + userId, [])).map(String));
    for (const event of events) {
      const basinId = Number(event.basin_id), eventId = String(event.event_id || "");
      if (selected.has(basinId) && PORTAL_BASINS.some((b) => b.id === basinId) && eventId && !seen.has(eventId)) eligible.add(eventId);
    }
  }
  const geocodeBudget = { remaining: 4 };
  for (const event of events) {
    if (event.kind === "segnalazione" && eligible.has(String(event.event_id || "")) && !cleanText(event.indirizzo)) {
      await reverseGeocodePortalSignal(env, event, geocodeBudget);
    }
  }
  let delivered = 0, duplicates = 0, skipped = 0, failed = 0;
  for (const userId of users) {
    const prefs = await getPrefs(env, userId);
    const selected = new Set(Array.isArray(prefs.portal_bacini) ? prefs.portal_bacini.map(Number) : []);
    if (!selected.size) { skipped += events.length; continue; }
    const key = "portal_notified:" + userId;
    const seen = new Set((await readJson(env, key, [])).map(String));
    let changed = false;
    for (const event of events) {
      const basinId = Number(event.basin_id), eventId = String(event.event_id || "");
      if (!selected.has(basinId) || !PORTAL_BASINS.some((b) => b.id === basinId)) { skipped++; continue; }
      if (!eventId || eventId.length > 180) { failed++; continue; }
      if (seen.has(eventId)) { duplicates++; continue; }
      const basin = PORTAL_BASINS.find((b) => b.id === basinId);
      const lines = event.kind === "segnalazione" ? [formatPortalSignal(event)] : [
        "<b>🔔 ALLARME — " + basin.name + "</b>",
        event.data ? "Data: " + htmlEscape(event.data) : "",
        event.comune ? "Comune: " + htmlEscape(event.comune) : "",
        event.note ? htmlEscape(event.note).slice(0, 1800) : "",
      ].filter(Boolean);
      try {
        await sendTelegram(env, userId, lines.join("\n"));
        seen.add(eventId);
        changed = true;
        delivered++;
      } catch (error) {
        failed++;
        console.error("Notifica CO non inviata a un utente:", error?.message || error);
      }
    }
    if (changed) await writeJson(env, key, [...seen].slice(-5000));
  }
  return { users: users.length, delivered, duplicates, skipped, failed };
}

async function reverseGeocodePortalSignal(env, event, budget) {
  if (cleanText(event.indirizzo)) return event;
  if (event.latitudine === null || event.latitudine === undefined || String(event.latitudine).trim() === "" ||
      event.longitudine === null || event.longitudine === undefined || String(event.longitudine).trim() === "") return event;
  const latitude = Number(event.latitudine), longitude = Number(event.longitudine);
  if (!Number.isFinite(latitude) || !Number.isFinite(longitude) ||
      latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180) return event;
  const coordinateKey = latitude.toFixed(6) + "," + longitude.toFixed(6);
  const cacheKey = "portal_geocode_osm:" + coordinateKey;
  const cached = await readJson(env, cacheKey, null);
  if (cached && Number(cached.checked_at) > Date.now() - 30 * 24 * 60 * 60 * 1000) {
    if (cached.address) {
      event.indirizzo = cached.address;
      event.indirizzo_source = "openstreetmap";
    }
    return event;
  }
  if (!budget || budget.remaining <= 0) return event;

  // Nominatim pubblico: per polling ricorrente massimo 4 richieste/minuto.
  const lastRequest = Number(await readRaw(env, "portal_geocode_osm_last_request") || 0);
  const waitMs = 15000 - (Date.now() - lastRequest);
  if (waitMs > 0) await new Promise((resolve) => setTimeout(resolve, waitMs));
  budget.remaining--;
  await writeRaw(env, "portal_geocode_osm_last_request", String(Date.now()));

  try {
    const query = new URL("https://nominatim.openstreetmap.org/reverse");
    query.searchParams.set("format", "jsonv2");
    query.searchParams.set("addressdetails", "1");
    query.searchParams.set("zoom", "18");
    query.searchParams.set("lat", String(latitude));
    query.searchParams.set("lon", String(longitude));
    const response = await fetch(query.toString(), {
      headers: {
        "User-Agent": "MonitorIdricoCO/1.0 (+https://github.com/Tangoooooooo/ven_3.1.0.4.0)",
        "Accept-Language": "it",
      },
      signal: AbortSignal.timeout(10000),
    });
    if (!response.ok) {
      console.warn("Reverse geocoding OpenStreetMap non disponibile: HTTP", response.status);
      return event;
    }
    const result = asObject(await response.json());
    const address = asObject(result.address);
    const road = cleanText(address.road || address.pedestrian || address.residential ||
      address.footway || address.path || address.cycleway || address.service);
    const house = cleanText(address.house_number);
    const postcode = cleanText(address.postcode);
    const locality = cleanText(address.city || address.town || address.village ||
      address.hamlet || address.municipality || address.suburb || event.comune);
    const street = [road, house].filter(Boolean).join(" ");
    const provinceCode = cleanText(address["ISO3166-2-lvl6"] || address["ISO3166-2-lvl5"] || "")
      .match(/IT-([A-Z]{2})$/i)?.[1]?.toUpperCase() || "";
    // Se non è mappata una strada, mostra comunque CAP e comune ricavati dalla mappa.
    const resolved = road
      ? [street, postcode, locality, provinceCode].filter(Boolean).join(", ").slice(0, 300)
      : [postcode, locality, provinceCode].filter(Boolean).join(" ").slice(0, 300);
    await writeJson(env, cacheKey, { address: resolved, checked_at: Date.now() });
    if (resolved) {
      event.indirizzo = resolved;
      event.indirizzo_source = "openstreetmap";
    }
  } catch (error) {
    console.warn("Reverse geocoding OpenStreetMap fallito:", error?.name || "errore");
  }
  return event;
}

function formatPortalSignal(event, testMode = false) {
  const dateValue = event.data ? new Date(event.data) : null;
  const dateParts = dateValue && Number.isFinite(dateValue.getTime()) ? new Intl.DateTimeFormat("it-IT", {
    timeZone: "Europe/Rome", day: "2-digit", month: "2-digit", year: "2-digit"
  }).format(dateValue) : htmlEscape(event.data || "");
  const timeParts = dateValue && Number.isFinite(dateValue.getTime()) ? new Intl.DateTimeFormat("it-IT", {
    timeZone: "Europe/Rome", hour: "2-digit", minute: "2-digit", hourCycle: "h23"
  }).format(dateValue) : "";
  const validCoords = event.latitudine !== "" && event.longitudine !== "" &&
    Number.isFinite(Number(event.latitudine)) && Number.isFinite(Number(event.longitudine));
  const lines = [
    testMode ? "🧪 <b>TEST SEGNALAZIONE REALE — NON È UNA NUOVA ALLERTA</b>" : "",
    "🕗 <i>Segnalazione</i> del <b>" + dateParts + "</b>" + (timeParts ? " ore <b>" + timeParts + "</b>" : ""),
    "🌐 <b>OSSERVATORIO DEI CITTADINI SULLE PIENE</b>",
    "👤 <i>Segnalante:</i> <b>Cittadino</b>",
    "⚠️ <i>Tipologia segnalazione:</i> <b>" + htmlEscape([event.categoria, event.titolo].filter(Boolean).join(" - ")) + "</b>",
    event.livello ? "🌊 <i>Livello dell'acqua:</i> <b>" + htmlEscape(event.livello) + "</b>" : "",
    event.note ? "📝 <i>Note:</i> " + htmlEscape(event.note) : "",
    event.indirizzo ? "📍 <i>" + (event.indirizzo_source === "openstreetmap" ? "Indirizzo indicativo (mappa):" : "Indirizzo:") + "</i>\n<a href=\"https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(event.indirizzo) + "\">" + htmlEscape(event.indirizzo) + "</a>" : "",
    event.indirizzo_source === "openstreetmap" ? "© OpenStreetMap contributors" : "",
    validCoords ? "🧭 <i>Coordinate GPS WGS84 decimali:</i>\n<a href=\"https://www.google.com/maps?q=" + encodeURIComponent(Number(event.latitudine) + "," + Number(event.longitudine)) + "\">" + htmlEscape(Number(event.latitudine).toFixed(7) + ", " + Number(event.longitudine).toFixed(7)) + "</a>" : "",
    ...(event.allegati || []).map((file, index) => (index === 0 ? "📸 <i>Documentazione fotografica:</i> " : "") + "<a href=\"" + htmlEscape(file.url) + "\">" + htmlEscape(file.name) + "</a>"),
  ].filter(Boolean);
  const testBanner = testMode ? lines.shift() : "";
  const header = lines.splice(0, 2).join("\n\n");
  return [testBanner, header, ...lines].filter(Boolean).join("\n\n");
}
async function internal(request, env, url) {
  if (!await requireSyncAuth(request, env)) return jsonResponse({ ok: false, error: "Non autorizzato" }, 401);
  const path = url.pathname;

  if (request.method === "GET" && path === "/internal/portal-test-request") {
    const pending = await readJson(env, "portal_signal_test_request", null);
    const fresh = pending && Date.now() - Number(pending.created_at || 0) < 15 * 60 * 1000;
    return jsonResponse({ ok: true, request: fresh ? pending : null });
  }
  if (request.method === "POST" && path === "/internal/portal-test-result") {
    const body = asObject(await request.json());
    const pending = await readJson(env, "portal_signal_test_request", null);
    if (!pending || body.request_id !== pending.request_id) return jsonResponse({ ok: false, error: "Richiesta test non valida o scaduta" }, 409);
    await writeJson(env, "portal_signal_test_request", null);
    const event = asObject(body.event);
    if (event.kind !== "segnalazione" || !PORTAL_BASINS.some((b) => b.id === Number(event.basin_id)) ||
        typeof event.event_id !== "string" || !event.event_id || event.event_id.length > 180) {
      const users = await listUsers(env);
      let delivered = 0, failed = 0;
      for (const id of users) {
        try {
          await sendTelegram(env, id, "🧪 <b>TEST SEGNALAZIONE</b>\nNessuna segnalazione reale validata disponibile negli ultimi 30 giorni. Nessun dato di esempio è stato inviato.");
          delivered++;
        } catch (error) {
          failed++;
          console.error("Esito test segnalazione non inviato:", error?.message || error);
        }
      }
      return jsonResponse({ ok: true, users: users.length, delivered, failed, reason: "no_signal" });
    }
    const clean = {
      ...event, basin_id: Number(event.basin_id),
      data: cleanText(event.data).slice(0, 80), comune: cleanText(event.comune).slice(0, 120),
      categoria: cleanText(event.categoria).slice(0, 120), titolo: cleanText(event.titolo).slice(0, 180),
      livello: cleanText(event.livello).slice(0, 80), note: cleanText(event.note).slice(0, 1800),
      indirizzo: cleanText(event.indirizzo).slice(0, 300),
      indirizzo_source: event.indirizzo_source === "openstreetmap" ? "openstreetmap" : "",
      latitudine: event.latitudine == null ? "" : String(event.latitudine).slice(0, 40),
      longitudine: event.longitudine == null ? "" : String(event.longitudine).slice(0, 40),
      allegati: Array.isArray(event.allegati) ? event.allegati.slice(0, 20).map((a) => {
        const item = asObject(a), url = cleanText(item.url).slice(0, 1000);
        return /^https:\/\//i.test(url) ? { url, name: cleanText(item.name || "Allegato").slice(0, 120) } : null;
      }).filter(Boolean) : [],
    };
    await reverseGeocodePortalSignal(env, clean, { remaining: 1 });
    const users = await listUsers(env);
    let delivered = 0, failed = 0;
    const message = formatPortalSignal(clean, true);
    for (const id of users) {
      try { await sendTelegram(env, id, message); delivered++; }
      catch (error) { failed++; console.error("Test segnalazione non inviato:", error?.message || error); }
    }
    return jsonResponse({ ok: true, users: users.length, delivered, failed });
  }

  if (request.method === "GET" && path === "/internal/portal-session") {
    const raw = await readRaw(env, "portal_api_session");
    let session = null;
    try { session = raw ? JSON.parse(raw) : null; } catch { session = null; }
    return jsonResponse({ ok: true, session });
  }
  if (request.method === "POST" && path === "/internal/portal-session") {
    const body = asObject(await request.json());
    const token = typeof body.token === "string" ? body.token.trim() : "";
    const cookie = typeof body.cookie === "string" ? body.cookie.trim() : "";
    // Restituisce solo la causa, mai il valore di token o cookie.
    if (!token) return jsonResponse({ ok: false, error: "Token sessione mancante" }, 400);
    if (token.length > 8192) return jsonResponse({ ok: false, error: "Token sessione troppo lungo" }, 400);
    if (/[\r\n]/.test(token)) return jsonResponse({ ok: false, error: "Token sessione contiene caratteri non consentiti" }, 400);
    if (!cookie) return jsonResponse({ ok: false, error: "Cookie sessione mancante" }, 400);
    if (cookie.length > 4096) return jsonResponse({ ok: false, error: "Cookie sessione troppo lungo" }, 400);
    if (/[\r\n;]/.test(cookie)) return jsonResponse({ ok: false, error: "Cookie sessione contiene caratteri non consentiti" }, 400);
    await writeRaw(env, "portal_api_session", JSON.stringify({ token, cookie, saved_at: Date.now() }));
    return jsonResponse({ ok: true });
  }

  if (request.method === "GET" && path === "/internal/dao-token") {
    const token = await readRaw(env, "dao_api_token");
    return jsonResponse({ ok: true, token });
  }
  if (request.method === "POST" && path === "/internal/dao-token") {
    const body = asObject(await request.json());
    const token = typeof body.token === "string" ? body.token.trim() : "";
    if (!token || token.length > 8192 || /[\r\n]/.test(token)) {
      return jsonResponse({ ok: false, error: "Token DAO non valido" }, 400);
    }
    await writeRaw(env, "dao_api_token", token);
    return jsonResponse({ ok: true });
  }

  if (request.method === "POST" && path === "/internal/portal-poll-status") {
    const body = asObject(await request.json());
    const status = body.status === "error" ? "error" : body.status === "ok" ? "ok" : "";
    if (!status) return jsonResponse({ ok: false, error: "Stato non valido" }, 400);
    const key = "portal_poll_health";
    const previous = await readJson(env, key, { status: "unknown" });
    if (status === "error") {
      const detail = cleanText(body.detail || "Errore non specificato").slice(0, 500);
      const basin = cleanText(body.basin || "").slice(0, 80);
      const code = cleanText(body.code || "").slice(0, 40);
      await writeJson(env, key, { status, detail, basin, code, updated_at: Date.now() });
      if (previous.status !== "error") {
        const message = [
          "⚠️ <b>Polling Osservatorio CO interrotto</b>",
          code ? "<b>Errore:</b> " + htmlEscape(code) : "",
          basin ? "<b>Bacino:</b> " + htmlEscape(basin) : "",
          "<b>Dettaglio:</b> " + htmlEscape(detail),
          "<b>Ora:</b> " + new Date().toLocaleString("it-IT", { timeZone: "Europe/Rome" }),
          "Le normali notifiche CO restano sospese fino al ripristino."
        ].filter(Boolean).join("\n");
        for (const id of adminIds(env)) {
          try { await sendTelegram(env, id, message); }
          catch (error) { console.error("Avviso polling non inviato:", error?.message || error); }
        }
      }
      return jsonResponse({ ok: true, notified: previous.status !== "error" });
    }
    await writeJson(env, key, { status: "ok", updated_at: Date.now() });
    if (previous.status === "error") {
      const message = [
        "✅ <b>Polling Osservatorio CO ripristinato</b>",
        "<b>Ora:</b> " + new Date().toLocaleString("it-IT", { timeZone: "Europe/Rome" }),
        "Il controllo è tornato operativo."
      ].join("\n");
      for (const id of adminIds(env)) {
        try { await sendTelegram(env, id, message); }
        catch (error) { console.error("Avviso ripristino non inviato:", error?.message || error); }
      }
    }
    return jsonResponse({ ok: true, recovered: previous.status === "error" });
  }

  if (request.method === "POST" && path === "/internal/portal-notifications") {
    const body = asObject(await request.json());
    const events = Array.isArray(body.events) ? body.events.slice(0, 200) : [];
    let clean = events.filter((event) => {
      const item = asObject(event);
      return ["segnalazione", "allarme"].includes(item.kind) &&
        PORTAL_BASINS.some((basin) => basin.id === Number(item.basin_id)) &&
        typeof item.event_id === "string" && item.event_id.length > 0 && item.event_id.length <= 180;
    }).map((event) => ({
      kind: event.kind, basin_id: Number(event.basin_id), event_id: event.event_id,
      data: cleanText(event.data).slice(0, 80), comune: cleanText(event.comune).slice(0, 120),
      categoria: cleanText(event.categoria).slice(0, 120), titolo: cleanText(event.titolo).slice(0, 180),
      livello: cleanText(event.livello).slice(0, 80), note: cleanText(event.note).slice(0, 1800),
      indirizzo: cleanText(event.indirizzo).slice(0, 300),
      indirizzo_source: event.indirizzo_source === "openstreetmap" ? "openstreetmap" : "",
      latitudine: event.latitudine === null || event.latitudine === undefined ? "" : String(event.latitudine).slice(0, 40),
      longitudine: event.longitudine === null || event.longitudine === undefined ? "" : String(event.longitudine).slice(0, 40),
      allegati: Array.isArray(event.allegati) ? event.allegati.slice(0, 20).map((a) => {
        const item = asObject(a);
        const url = cleanText(item.url || item.href || item.downloadUrl || item.fileUrl || (typeof a === "string" ? a : "")).slice(0, 1000);
        const name = cleanText(item.nome || item.name || item.fileName || "Allegato").slice(0, 120);
        return /^https:\/\//i.test(url) ? { url, name } : null;
      }).filter(Boolean) : [],
    }));
    // Primo ciclo: memorizza gli eventi già presenti senza inviarli come novità.
    // Evita notifiche arretrate al primo avvio in produzione, sia per segnalazioni sia per allarmi.
    let baselineSuppressed = 0;
    for (const kind of ["segnalazione", "allarme"]) {
      const baselineKey = kind === "allarme" ? "portal_alarm_baseline_v1" : "portal_signal_baseline_v1";
      const baseline = await readJson(env, baselineKey, null);
      if (baseline === null) {
        const existingIds = clean.filter((event) => event.kind === kind).map((event) => event.event_id);
        await writeJson(env, baselineKey, existingIds.slice(-10000));
        baselineSuppressed += existingIds.length;
        clean = clean.filter((event) => event.kind !== kind);
      } else {
        const baselineIds = new Set(Array.isArray(baseline) ? baseline.map(String) : []);
        const before = clean.length;
        clean = clean.filter((event) => event.kind !== kind || !baselineIds.has(event.event_id));
        baselineSuppressed += before - clean.length;
      }
    }
    if (!clean.length) {
      return jsonResponse({ ok: true, baseline_suppressed: baselineSuppressed, users: 0, delivered: 0, duplicates: 0, skipped: 0, failed: 0 });
    }
    const result = await dispatchPortalNotifications(env, clean);
    return jsonResponse({ ok: true, baseline_suppressed: baselineSuppressed, ...result });
  }

  if (request.method === "GET" && path === "/internal/users") {
    const ids = await listUsers(env), users = [];
    for (const id of ids) users.push({ telegram_id: id, prefs: await getPrefs(env, id) });
    return jsonResponse({ ok: true, users });
  }
  if (path === "/internal/user-state" && request.method === "GET") {
    const id = url.searchParams.get("user_id") || "";
    if (!validTelegramId(id) || !await isAuthorized(env, id)) return jsonResponse({ ok: false, error: "Utente non valido" }, 400);
    return jsonResponse({ ok: true, state: await readJson(env, stateKey(id), {}) });
  }
  if (path === "/internal/user-state" && request.method === "POST") {
    const body = asObject(await request.json()), id = String(body.user_id || ""), state = asObject(body.state);
    if (!validTelegramId(id) || !await isAuthorized(env, id)) return jsonResponse({ ok: false, error: "Utente non valido" }, 400);
    const encoded = JSON.stringify(state);
    if (encoded.length > 500000) return jsonResponse({ ok: false, error: "Stato utente troppo grande" }, 413);
    await writeRaw(env, stateKey(id), encoded);
    return jsonResponse({ ok: true });
  }
  if (request.method === "GET" && path === "/internal/prefs") {
    const id = Array.from(adminIds(env)).at(0), raw = await readRaw(env, prefsKey(id));
    const runtime = await readJson(env, "runtime_prefs", {});
    return jsonResponse({ ok: true, initialized: raw !== null, prefs: { ...asObject(runtime), ...await getPrefs(env, id) } });
  }
  if (request.method === "POST" && path === "/internal/bootstrap") {
    const body = asObject(await request.json()), id = Array.from(adminIds(env)).at(0);
    if (await readRaw(env, prefsKey(id)) !== null) return jsonResponse({ ok: true, initialized: true, already_initialized: true });
    const incoming = asObject(body.prefs), legacy = asObject(await readJson(env, "user_prefs", {}));
    const prefs = { ...DEFAULT_PREFS }, runtime = {};
    for (const [key, value] of Object.entries(incoming)) if (USER_PREF_KEYS.has(key)) prefs[key] = value;
    for (const [key, value] of Object.entries(legacy)) if (USER_PREF_KEYS.has(key)) prefs[key] = value;
    for (const [key, value] of Object.entries(incoming)) if (!USER_PREF_KEYS.has(key)) runtime[key] = value;
    await savePrefs(env, id, prefs);
    await writeJson(env, "runtime_prefs", runtime);
    return jsonResponse({ ok: true, initialized: true, bootstrapped: true, admin_id: id });
  }
  if (request.method === "POST" && path === "/internal/runtime") {
    const body = asObject(await request.json()), runtime = {};
    for (const [key, value] of Object.entries(asObject(body.runtime))) if (!USER_PREF_KEYS.has(key)) runtime[key] = value;
    await writeJson(env, "runtime_prefs", { ...asObject(await readJson(env, "runtime_prefs", {})), ...runtime });
    return jsonResponse({ ok: true });
  }
  if (request.method === "POST" && path === "/internal/state") {
    const body = asObject(await request.json()), state = asObject(body.state), encoded = JSON.stringify(state);
    if (encoded.length > 1900000) return jsonResponse({ ok: false, error: "Archivio stato troppo grande" }, 413);
    await writeRaw(env, "state", encoded);
    return jsonResponse({ ok: true });
  }
  return jsonResponse({ ok: false, error: "Endpoint interno non trovato" }, 404);
}

export default {
  async fetch(request, env) {
    try {
      const url = new URL(request.url);
      if (request.method === "GET" && url.pathname === "/health") return jsonResponse({ ok: true, service: "monitor-idrico-telegram", multiuser: true });
      if (request.method === "POST" && url.pathname === "/telegram") return await handleTelegram(request, env);
      if (url.pathname.startsWith("/internal/")) return await internal(request, env, url);
      if (request.method === "POST" && url.pathname === "/admin/register") return await registerWebhook(request, env);
      if (request.method === "GET" && url.pathname === "/") return new Response("Monitor idrico Telegram Worker. Health: /health", { headers: { "content-type": "text/plain; charset=utf-8" } });
      return jsonResponse({ ok: false, error: "Not found" }, 404);
    } catch (error) {
      console.error("Worker error:", error?.stack || error);
      return jsonResponse({ ok: false, error: "Errore interno del Worker" }, 500);
    }
  },
};
