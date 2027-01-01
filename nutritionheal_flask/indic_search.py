"""Multilingual (EN/HI/MR/GU) dish names, script normalization, and typo-tolerant fuzzy search."""

import re
from difflib import SequenceMatcher

# Curated idiomatic translations for base dishes -> (Hindi, Marathi, Gujarati)
EXACT_DISH_NAMES = {
    "misal_pav": ("\u092e\u093f\u0938\u0932 \u092a\u093e\u0935", "\u092e\u093f\u0938\u0933 \u092a\u093e\u0935", "\u0aae\u0abf\u0ab8\u0ab3 \u0aaa\u0abe\u0ab5"),
    "vada_pav": ("\u0935\u0921\u093c\u093e \u092a\u093e\u0935", "\u0935\u0921\u093e \u092a\u093e\u0935", "\u0ab5\u0aa1\u0abe \u0aaa\u0abe\u0ab5"),
    "poha": ("\u092a\u094b\u0939\u093e", "\u092a\u094b\u0939\u0947", "\u0aaa\u0acc\u0a82\u0a86"),
    "pav_bhaji": ("\u092a\u093e\u0935 \u092d\u093e\u091c\u0940", "\u092a\u093e\u0935 \u092d\u093e\u091c\u0940", "\u0aaa\u0abe\u0ab5 \u0aad\u0abe\u0a9c\u0ac0"),
    "thalipeeth": ("\u0926\u0939\u0940 \u0915\u0947 \u0938\u093e\u0925 \u0925\u093e\u0932\u0940\u092a\u0940\u0920", "\u0926\u0939\u094d\u092f\u093e\u0938\u0939 \u0925\u093e\u0932\u0940\u092a\u0940\u0920", "\u0aa6\u0ab9\u0ac0\u0a82 \u0ab8\u0abe\u0aa5\u0ac7 \u0aa5\u0abe\u0ab2\u0ac0\u0aaa\u0ac0\u0aa0"),
    "sabudana_khichdi": ("\u0938\u093e\u092c\u0942\u0926\u093e\u0928\u093e \u0916\u093f\u091a\u0921\u093c\u0940", "\u0938\u093e\u092c\u0941\u0926\u093e\u0923\u093e \u0916\u093f\u091a\u0921\u0940", "\u0ab8\u0abe\u0aac\u0ac1\u0aa6\u0abe\u0aa3\u0abe \u0a96\u0ac0\u0a9a\u0aa1\u0ac0"),
    "egg_bhurji_pav": ("\u0905\u0902\u0921\u093e \u092d\u0941\u0930\u094d\u091c\u0940 \u092a\u093e\u0935", "\u0905\u0902\u0921\u0947 \u092d\u0941\u0930\u094d\u091c\u0940 \u092a\u093e\u0935", "\u0a88\u0a82\u0aa1\u0abe \u0aad\u0ac1\u0ab0\u0a9c\u0ac0 \u0aaa\u0abe\u0ab5"),
    "dhokla": ("\u0916\u092e\u0923 \u0922\u094b\u0915\u0932\u093e", "\u0916\u092e\u0923 \u0922\u094b\u0915\u0933\u093e", "\u0a96\u0aae\u0aa3 \u0aa2\u0acb\u0a95\u0ab3\u0abe"),
    "thepla": ("\u092e\u0947\u0925\u0940 \u0925\u0947\u092a\u0932\u093e", "\u092e\u0947\u0925\u0940 \u0925\u0947\u092a\u0932\u093e", "\u0aae\u0ac7\u0aa5\u0ac0 \u0aa5\u0ac7\u0aaa\u0ab2\u0abe"),
    "khichdi_kadhi": ("\u0917\u0941\u091c\u0930\u093e\u0924\u0940 \u0916\u093f\u091a\u0921\u093c\u0940 \u0915\u0922\u093c\u0940", "\u0917\u0941\u091c\u0930\u093e\u0924\u0940 \u0916\u093f\u091a\u0921\u0940 \u0915\u0922\u0940", "\u0a97\u0ac1\u0a9c\u0ab0\u0abe\u0aa4\u0ac0 \u0a96\u0ac0\u0a9a\u0aa1\u0ac0 \u0a95\u0aa2\u0ac0"),
    "rajma_rice": ("\u0930\u093e\u091c\u092e\u093e \u091a\u093e\u0935\u0932", "\u0930\u093e\u091c\u092e\u093e \u092d\u093e\u0924", "\u0ab0\u0abe\u0a9c\u0aae\u0abe \u0aad\u0abe\u0aa4"),
    "chole_rice": ("\u091b\u094b\u0932\u0947 \u091a\u093e\u0935\u0932", "\u091b\u094b\u0932\u0947 \u092d\u093e\u0924", "\u0a9b\u0acb\u0ab2\u0ac7 \u0aad\u0abe\u0aa4"),
    "paneer_paratha": ("\u092a\u0928\u0940\u0930 \u092a\u0930\u093e\u0920\u093e", "\u092a\u0928\u0940\u0930 \u092a\u0930\u093e\u0920\u093e", "\u0aaa\u0aa8\u0ac0\u0ab0 \u0aaa\u0ab0\u0acb\u0aa0\u0abe"),
    "dal_tadka_roti": ("\u0926\u093e\u0932 \u0924\u0921\u093c\u0915\u093e \u0914\u0930 \u0930\u094b\u091f\u0940", "\u0921\u093e\u0933 \u0924\u0921\u0915\u093e \u0906\u0923\u093f \u092a\u094b\u0933\u0940", "\u0aa6\u0abe\u0ab3 \u0aa4\u0aa1\u0a95\u0abe \u0a85\u0aa8\u0ac7 \u0ab0\u0acb\u0a9f\u0ab2\u0ac0"),
    "dal_rice": ("\u0926\u093e\u0932 \u091a\u093e\u0935\u0932", "\u0935\u0930\u0923 \u092d\u093e\u0924", "\u0aa6\u0abe\u0ab3 \u0aad\u0abe\u0aa4"),
    "dal_khichdi": ("\u0926\u093e\u0932 \u0916\u093f\u091a\u0921\u093c\u0940", "\u0921\u093e\u0933 \u0916\u093f\u091a\u0921\u0940", "\u0aa6\u0abe\u0ab3 \u0a96\u0ac0\u0a9a\u0aa1\u0ac0"),
    "veg_pulao": ("\u0935\u0947\u091c \u092a\u0941\u0932\u093e\u0935", "\u0935\u094d\u0939\u0947\u091c \u092a\u0941\u0932\u093e\u0935", "\u0ab5\u0ac7\u0a9c \u0aaa\u0ac1\u0ab2\u0abe\u0ab5"),
    "dal_baati": ("\u0926\u093e\u0932 \u092c\u093e\u091f\u0940 \u091a\u0942\u0930\u092e\u093e", "\u0921\u093e\u0933 \u092c\u093e\u091f\u0940 \u091a\u0941\u0930\u092e\u093e", "\u0aa6\u0abe\u0ab3 \u0aac\u0abe\u0a9f\u0ac0 \u0a9a\u0ac2\u0ab0\u0aae\u0abe"),
    "kashmiri_dum_aloo": ("\u0915\u0936\u094d\u092e\u0940\u0930\u0940 \u0926\u092e \u0906\u0932\u0942 \u091a\u093e\u0935\u0932", "\u0915\u093e\u0936\u094d\u092e\u093f\u0930\u0940 \u0926\u092e \u0906\u0932\u0942 \u092d\u093e\u0924", "\u0a95\u0abe\u0ab6\u0acd\u0aae\u0ac0\u0ab0\u0ac0 \u0aa6\u0aae \u0a86\u0ab2\u0ac2 \u0aad\u0abe\u0aa4"),
    "idli_sambar": ("\u0907\u0921\u0932\u0940 \u0938\u093e\u0902\u092c\u0930", "\u0907\u0921\u0932\u0940 \u0938\u093e\u0902\u092c\u093e\u0930", "\u0a88\u0aa1\u0ab2\u0ac0 \u0ab8\u0a82\u0aad\u0abe\u0ab0"),
    "masala_dosa": ("\u092e\u0938\u093e\u0932\u093e \u0921\u094b\u0938\u093e", "\u092e\u0938\u093e\u0932\u093e \u0921\u094b\u0938\u093e", "\u0aae\u0ab8\u0abe\u0ab2\u0abe \u0aa2\u0acb\u0ab8\u0abe"),
    "upma": ("\u0935\u0947\u091c \u0909\u092a\u092e\u093e", "\u092d\u093e\u091c\u094d\u092f\u093e\u0902\u091a\u093e \u0909\u092a\u092e\u093e", "\u0ab5\u0ac7\u0a9c \u0a89\u0aaa\u0aae\u0abe"),
    "curd_rice": ("\u0926\u0939\u0940 \u091a\u093e\u0935\u0932", "\u0926\u0939\u0940 \u092d\u093e\u0924", "\u0aa6\u0ab9\u0ac0\u0a82 \u0aad\u0abe\u0aa4"),
    "sprouts_chaat": ("\u0905\u0902\u0915\u0941\u0930\u093f\u0924 \u091a\u093e\u091f", "\u092e\u094b\u0921 \u0906\u0932\u0947\u0932\u094d\u092f\u093e \u0915\u0921\u0927\u093e\u0928\u094d\u092f\u093e\u0902\u091a\u0940 \u091a\u093e\u091f", "\u0aab\u0aa3\u0a97\u0abe\u0ab5\u0ac7\u0ab2\u0abe \u0a95\u0aa0\u0acb\u0ab3 \u0a9a\u0abe\u0a9f"),
    "bhel": ("\u092d\u0947\u0932 \u092a\u0942\u0930\u0940", "\u092d\u0947\u0933 \u092a\u0941\u0930\u0940", "\u0aad\u0ac7\u0ab3 \u0aaa\u0ac2\u0ab0\u0ac0"),
    "veg_biryani": ("\u0935\u0947\u091c \u092c\u093f\u0930\u092f\u093e\u0928\u0940", "\u0935\u094d\u0939\u0947\u091c \u092c\u093f\u0930\u094d\u092f\u093e\u0923\u0940", "\u0ab5\u0ac7\u0a9c \u0aac\u0abf\u0ab0\u0aaf\u0abe\u0aa8\u0ac0"),
    "chicken_biryani": ("\u0939\u0948\u0926\u0930\u093e\u092c\u093e\u0926\u0940 \u091a\u093f\u0915\u0928 \u092c\u093f\u0930\u092f\u093e\u0928\u0940", "\u0939\u0948\u0926\u0930\u093e\u092c\u093e\u0926\u0940 \u091a\u093f\u0915\u0928 \u092c\u093f\u0930\u094d\u092f\u093e\u0923\u0940", "\u0ab9\u0ac8\u0aa6\u0ab0\u0abe\u0aac\u0abe\u0aa6\u0ac0 \u0a9a\u0abf\u0a95\u0aa8 \u0aac\u0abf\u0ab0\u0aaf\u0abe\u0aa8\u0ac0"),
    "chicken_curry_rice": ("\u091a\u093f\u0915\u0928 \u0915\u0930\u0940 \u091a\u093e\u0935\u0932", "\u091a\u093f\u0915\u0928 \u0915\u0930\u0940 \u092d\u093e\u0924", "\u0a9a\u0abf\u0a95\u0aa8 \u0a95\u0ab0\u0ac0 \u0aad\u0abe\u0aa4"),
    "fish_curry_rice": ("\u0917\u094b\u0935\u0928 \u092b\u093f\u0936 \u0915\u0930\u0940 \u091a\u093e\u0935\u0932", "\u0917\u094b\u0935\u0928 \u092e\u093e\u0938\u093e \u0915\u0930\u0940 \u092d\u093e\u0924", "\u0a97\u0acb\u0ab5\u0aa8 \u0aab\u0abf\u0ab6 \u0a95\u0ab0\u0ac0 \u0aad\u0abe\u0aa4"),
    "machher_jhol": ("\u092e\u093e\u091b\u0947\u0930 \u091d\u094b\u0932 \u0914\u0930 \u091a\u093e\u0935\u0932", "\u092e\u093e\u091b\u0947\u0930 \u091d\u094b\u0932 \u0906\u0923\u093f \u092d\u093e\u0924", "\u0aae\u0abe\u0a9b\u0ac7\u0ab0 \u0a9d\u0acb\u0ab2 \u0a85\u0aa8\u0ac7 \u0aad\u0abe\u0aa4"),
    "bengali_khichuri": ("\u092c\u0902\u0917\u093e\u0932\u0940 \u0916\u093f\u091a\u0941\u0921\u093c\u0940", "\u092c\u0902\u0917\u093e\u0932\u0940 \u0916\u093f\u091a\u0941\u0921\u0940", "\u0aac\u0a82\u0a97\u0abe\u0ab3\u0ac0 \u0a96\u0ac0\u0a9a\u0ac1\u0aa1\u0ac0"),
    "fried_rice": ("\u0935\u0947\u091c \u092b\u094d\u0930\u093e\u0907\u0921 \u0930\u093e\u0907\u0938", "\u0935\u094d\u0939\u0947\u091c \u092b\u094d\u0930\u093e\u0908\u0921 \u0930\u093e\u0908\u0938", "\u0ab5\u0ac7\u0a9c \u0aab\u0acd\u0ab0\u0abe\u0a88\u0aa1 \u0ab0\u0abe\u0a88\u0ab8"),
    "hakka_noodles": ("\u0935\u0947\u091c \u0939\u0915\u094d\u0915\u093e \u0928\u0942\u0921\u0932\u094d\u0938", "\u0935\u094d\u0939\u0947\u091c \u0939\u0915\u094d\u0915\u093e \u0928\u0941\u0921\u0932\u094d\u0938", "\u0ab5\u0ac7\u0a9c \u0ab9\u0a95\u0acd\u0a95\u0abe \u0aa8\u0ac2\u0aa1\u0ab2\u0acd\u0ab8"),
    "manchow_soup": ("\u0935\u0947\u091c \u092e\u0928\u091a\u093e\u0909 \u0938\u0942\u092a", "\u0935\u094d\u0939\u0947\u091c \u092e\u0902\u091a\u093e\u090a \u0938\u0942\u092a", "\u0ab5\u0ac7\u0a9c \u0aae\u0aa8\u0a9a\u0abe\u0a89 \u0ab8\u0ac2\u0aaa"),
    "roti": ("\u0930\u094b\u091f\u0940", "\u092a\u094b\u0933\u0940 / \u091a\u092a\u093e\u0924\u0940", "\u0ab0\u0acb\u0a9f\u0ab2\u0ac0"),
    "sabji": ("\u092e\u093f\u0915\u094d\u0938 \u0935\u0947\u091c \u0938\u092c\u094d\u091c\u0940", "\u092e\u093f\u0915\u094d\u0938 \u092d\u093e\u091c\u0940", "\u0aae\u0abf\u0a95\u0acd\u0ab8 \u0ab6\u0abe\u0a95"),
    "rice": ("\u0909\u092c\u0932\u0947 \u091a\u093e\u0935\u0932", "\u0935\u093e\u092b\u0935\u0932\u0947\u0932\u093e \u092d\u093e\u0924", "\u0aad\u0abe\u0aa4"),
}

# Word-level dictionary -> (Hindi, Marathi, Gujarati)
WORD_GLOSSARY = {
    "with": ("\u0915\u0947 \u0938\u093e\u0925", "\u0938\u0939", "\u0ab8\u0abe\u0aa5\u0ac7"),
    "and": ("\u0914\u0930", "\u0906\u0923\u093f", "\u0a85\u0aa8\u0ac7"),
    "in": ("\u092e\u0947\u0902", "\u092e\u0927\u094d\u092f\u0947", "\u0aae\u0abe\u0a82"),
    "of": ("\u0915\u093e", "\u091a\u093e", "\u0aa8\u0ac1\u0a82"),
    "dal": ("\u0926\u093e\u0932", "\u0921\u093e\u0933", "\u0aa6\u0abe\u0ab3"),
    "rice": ("\u091a\u093e\u0935\u0932", "\u092d\u093e\u0924", "\u0aad\u0abe\u0aa4"),
    "chicken": ("\u091a\u093f\u0915\u0928", "\u091a\u093f\u0915\u0928", "\u0a9a\u0abf\u0a95\u0aa8"),
    "curry": ("\u0915\u0930\u0940", "\u0915\u0930\u0940", "\u0a95\u0ab0\u0ac0"),
    "aloo": ("\u0906\u0932\u0942", "\u092c\u091f\u093e\u091f\u093e", "\u0aac\u0a9f\u0abe\u0a95\u0abe"),
    "potato": ("\u0906\u0932\u0942", "\u092c\u091f\u093e\u091f\u093e", "\u0aac\u0a9f\u0abe\u0a95\u0abe"),
    "batata": ("\u0906\u0932\u0942", "\u092c\u091f\u093e\u091f\u093e", "\u0aac\u0a9f\u0abe\u0a95\u0abe"),
    "fry": ("\u092b\u094d\u0930\u093e\u0908", "\u092b\u094d\u0930\u093e\u092f", "\u0aab\u0acd\u0ab0\u0abe\u0aaf"),
    "fried": ("\u0924\u0932\u093e", "\u0924\u0933\u0932\u0947\u0932\u0947", "\u0aa4\u0ab3\u0ac7\u0ab2\u0ac1\u0a82"),
    "paratha": ("\u092a\u0930\u093e\u0920\u093e", "\u092a\u0930\u093e\u0920\u093e", "\u0aaa\u0ab0\u0acb\u0aa0\u0abe"),
    "bhaji": ("\u092d\u093e\u091c\u0940", "\u092d\u093e\u091c\u0940", "\u0aad\u0abe\u0a9c\u0ac0"),
    "chutney": ("\u091a\u091f\u0928\u0940", "\u091a\u091f\u0923\u0940", "\u0a9a\u0a9f\u0aa3\u0ac0"),
    "paneer": ("\u092a\u0928\u0940\u0930", "\u092a\u0928\u0940\u0930", "\u0aaa\u0aa8\u0ac0\u0ab0"),
    "sweet": ("\u092e\u0940\u0920\u093e", "\u0917\u094b\u0921", "\u0aae\u0ac0\u0aa0\u0ac1\u0a82"),
    "egg": ("\u0905\u0902\u0921\u093e", "\u0905\u0902\u0921\u0947", "\u0a88\u0a82\u0aa1\u0ac1\u0a82"),
    "eggs": ("\u0905\u0902\u0921\u0947", "\u0905\u0902\u0921\u0940", "\u0a88\u0a82\u0aa1\u0abe"),
    "milk": ("\u0926\u0942\u0927", "\u0926\u0942\u0927", "\u0aa6\u0ac2\u0aa7"),
    "coconut": ("\u0928\u093e\u0930\u093f\u092f\u0932", "\u0916\u094b\u092c\u0930\u0947", "\u0aa8\u0abe\u0ab3\u0abf\u0aaf\u0ac7\u0ab0"),
    "roti": ("\u0930\u094b\u091f\u0940", "\u092a\u094b\u0933\u0940", "\u0ab0\u0acb\u0a9f\u0ab2\u0ac0"),
    "chana": ("\u091a\u0928\u093e", "\u0939\u0930\u092d\u0930\u093e", "\u0a9a\u0aa3\u0abe"),
    "mutton": ("\u092e\u091f\u0928", "\u092e\u091f\u0923", "\u0aae\u0a9f\u0aa8"),
    "sabzi": ("\u0938\u092c\u094d\u091c\u0940", "\u092d\u093e\u091c\u0940", "\u0ab6\u0abe\u0a95"),
    "sabji": ("\u0938\u092c\u094d\u091c\u0940", "\u092d\u093e\u091c\u0940", "\u0ab6\u0abe\u0a95"),
    "masala": ("\u092e\u0938\u093e\u0932\u093e", "\u092e\u0938\u093e\u0932\u093e", "\u0aae\u0ab8\u0abe\u0ab2\u0abe"),
    "moong": ("\u092e\u0942\u0902\u0917", "\u092e\u0942\u0917", "\u0aae\u0a97"),
    "fish": ("\u092e\u091b\u0932\u0940", "\u092e\u093e\u0938\u093e", "\u0aae\u0abe\u0a9b\u0ab2\u0ac0"),
    "matar": ("\u092e\u091f\u0930", "\u0935\u093e\u091f\u093e\u0923\u093e", "\u0ab5\u0a9f\u0abe\u0aa3\u0abe"),
    "peas": ("\u092e\u091f\u0930", "\u0935\u093e\u091f\u093e\u0923\u093e", "\u0ab5\u0a9f\u0abe\u0aa3\u0abe"),
    "methi": ("\u092e\u0947\u0925\u0940", "\u092e\u0947\u0925\u0940", "\u0aae\u0ac7\u0aa5\u0ac0"),
    "raw": ("\u0915\u091a\u094d\u091a\u093e", "\u0915\u091a\u094d\u091a\u0947", "\u0a95\u0abe\u0a9a\u0ac1\u0a82"),
    "vegetable": ("\u0938\u092c\u094d\u091c\u0940", "\u092d\u093e\u091c\u0940", "\u0ab6\u0abe\u0a95\u0aad\u0abe\u0a9c\u0ac0"),
    "vegetables": ("\u0938\u092c\u094d\u091c\u093f\u092f\u093e\u0902", "\u092d\u093e\u091c\u094d\u092f\u093e", "\u0ab6\u0abe\u0a95\u0aad\u0abe\u0a9c\u0ac0"),
    "veg": ("\u0935\u0947\u091c", "\u0935\u094d\u0939\u0947\u091c", "\u0ab5\u0ac7\u0a9c"),
    "plain": ("\u0938\u093e\u0926\u093e", "\u0938\u093e\u0927\u093e", "\u0ab8\u0abe\u0aa6\u0ac1\u0a82"),
    "vada": ("\u0935\u0921\u093c\u093e", "\u0935\u0921\u093e", "\u0ab5\u0aa1\u0abe"),
    "gajar": ("\u0917\u093e\u091c\u0930", "\u0917\u093e\u091c\u0930", "\u0a97\u0abe\u0a9c\u0ab0"),
    "carrot": ("\u0917\u093e\u091c\u0930", "\u0917\u093e\u091c\u0930", "\u0a97\u0abe\u0a9c\u0ab0"),
    "mango": ("\u0906\u092e", "\u0906\u0902\u092c\u093e", "\u0a95\u0ac7\u0ab0\u0ac0"),
    "palak": ("\u092a\u093e\u0932\u0915", "\u092a\u093e\u0932\u0915", "\u0aaa\u0abe\u0ab2\u0a95"),
    "spinach": ("\u092a\u093e\u0932\u0915", "\u092a\u093e\u0932\u0915", "\u0aaa\u0abe\u0ab2\u0a95"),
    "pyaz": ("\u092a\u094d\u092f\u093e\u091c\u093c", "\u0915\u093e\u0902\u0926\u093e", "\u0aa1\u0ac1\u0a82\u0a97\u0ab3\u0ac0"),
    "onion": ("\u092a\u094d\u092f\u093e\u091c\u093c", "\u0915\u093e\u0902\u0926\u093e", "\u0aa1\u0ac1\u0a82\u0a97\u0ab3\u0ac0"),
    "boiled": ("\u0909\u092c\u0932\u093e", "\u0909\u0915\u0921\u0932\u0947\u0932\u0947", "\u0aac\u0abe\u0aab\u0ac7\u0ab2\u0ac1\u0a82"),
    "home": ("\u0918\u0930\u0947\u0932\u0942", "\u0918\u0930\u0917\u0941\u0924\u0940", "\u0a98\u0ab0\u0aa8\u0ac1\u0a82"),
    "besan": ("\u092c\u0947\u0938\u0928", "\u092c\u0947\u0938\u0928", "\u0aac\u0ac7\u0ab8\u0aa8"),
    "style": ("\u0938\u094d\u091f\u093e\u0907\u0932", "\u092a\u0926\u094d\u0927\u0924\u0940\u091a\u0947", "\u0ab6\u0ac8\u0ab2\u0ac0"),
    "kheer": ("\u0916\u0940\u0930", "\u0916\u0940\u0930", "\u0a96\u0ac0\u0ab0"),
    "chaat": ("\u091a\u093e\u091f", "\u091a\u093e\u091f", "\u0a9a\u0abe\u0a9f"),
    "pakora": ("\u092a\u0915\u094b\u0921\u093c\u093e", "\u092d\u091c\u0940", "\u0aad\u0a9c\u0abf\u0aaf\u0abe"),
    "halwa": ("\u0939\u0932\u0935\u093e", "\u0936\u093f\u0930\u093e / \u0939\u0932\u0935\u093e", "\u0ab9\u0ab2\u0ab5\u0acb"),
    "khichdi": ("\u0916\u093f\u091a\u0921\u093c\u0940", "\u0916\u093f\u091a\u0921\u0940", "\u0a96\u0ac0\u0a9a\u0aa1\u0ac0"),
    "pulao": ("\u092a\u0941\u0932\u093e\u0935", "\u092a\u0941\u0932\u093e\u0935", "\u0aaa\u0ac1\u0ab2\u0abe\u0ab5"),
    "dry": ("\u0938\u0942\u0916\u093e", "\u0938\u0941\u0915\u0947", "\u0ab8\u0ac2\u0a95\u0ac1\u0a82"),
    "gourd": ("\u0932\u094c\u0915\u0940", "\u092d\u094b\u092a\u0933\u093e", "\u0aa6\u0ac2\u0aa7\u0ac0"),
    "banana": ("\u0915\u0947\u0932\u093e", "\u0915\u0947\u0933\u0947", "\u0a95\u0ac7\u0ab3\u0ac1\u0a82"),
    "jaggery": ("\u0917\u0941\u0921\u093c", "\u0917\u0942\u0933", "\u0a97\u0acb\u0ab3"),
    "gur": ("\u0917\u0941\u0921\u093c", "\u0917\u0942\u0933", "\u0a97\u0acb\u0ab3"),
    "ghee": ("\u0918\u0940", "\u0924\u0942\u092a", "\u0a98\u0ac0"),
    "dahi": ("\u0926\u0939\u0940", "\u0926\u0939\u0940", "\u0aa6\u0ab9\u0ac0\u0a82"),
    "curd": ("\u0926\u0939\u0940", "\u0926\u0939\u0940", "\u0aa6\u0ab9\u0ac0\u0a82"),
    "soup": ("\u0938\u0942\u092a", "\u0938\u0942\u092a", "\u0ab8\u0ac2\u0aaa"),
    "chawal": ("\u091a\u093e\u0935\u0932", "\u092d\u093e\u0924", "\u0aad\u0abe\u0aa4"),
    "pav": ("\u092a\u093e\u0935", "\u092a\u093e\u0935", "\u0aaa\u0abe\u0ab5"),
    "bread": ("\u092c\u094d\u0930\u0947\u0921", "\u092c\u094d\u0930\u0947\u0921", "\u0aac\u0acd\u0ab0\u0ac7\u0aa1"),
    "pork": ("\u092a\u094b\u0930\u094d\u0915", "\u092a\u094b\u0930\u094d\u0915", "\u0aaa\u0acb\u0ab0\u0acd\u0a95"),
    "dosa": ("\u0921\u094b\u0938\u093e", "\u0921\u094b\u0938\u093e", "\u0aa2\u0acb\u0ab8\u0abe"),
    "flour": ("\u0906\u091f\u093e", "\u092a\u0940\u0920", "\u0ab2\u0acb\u0a9f"),
    "dried": ("\u0938\u0942\u0916\u093e", "\u0938\u0941\u0915\u0935\u0932\u0947\u0932\u0947", "\u0ab8\u0ac2\u0a95\u0ac1\u0a82"),
    "chilli": ("\u092e\u093f\u0930\u094d\u091a", "\u092e\u093f\u0930\u091a\u0940", "\u0aae\u0ab0\u0a9a\u0ac1\u0a82"),
    "mirch": ("\u092e\u093f\u0930\u094d\u091a", "\u092e\u093f\u0930\u091a\u0940", "\u0aae\u0ab0\u0a9a\u0ac1\u0a82"),
    "kadhi": ("\u0915\u0922\u093c\u0940", "\u0915\u0922\u0940", "\u0a95\u0aa2\u0ac0"),
    "gobhi": ("\u0917\u094b\u092d\u0940", "\u092b\u094d\u0932\u0949\u0935\u0930", "\u0aab\u0ac1\u0ab2\u0abe\u0ab5\u0ab0"),
    "green": ("\u0939\u0930\u093e", "\u0939\u093f\u0930\u0935\u093e", "\u0ab2\u0ac0\u0ab2\u0ac1\u0a82"),
    "ladoo": ("\u0932\u0921\u094d\u0921\u0942", "\u0932\u093e\u0921\u0942", "\u0ab2\u0abe\u0aa1\u0ac1"),
    "tomato": ("\u091f\u092e\u093e\u091f\u0930", "\u091f\u094b\u092e\u0945\u091f\u094b", "\u0a9f\u0abe\u0aae\u0ac7\u0a9f\u0abe"),
    "tamatar": ("\u091f\u092e\u093e\u091f\u0930", "\u091f\u094b\u092e\u0945\u091f\u094b", "\u0a9f\u0abe\u0aae\u0ac7\u0a9f\u0abe"),
    "shaak": ("\u0938\u092c\u094d\u091c\u0940", "\u092d\u093e\u091c\u0940", "\u0ab6\u0abe\u0a95"),
    "rassa": ("\u0930\u0938\u094d\u0938\u093e", "\u0930\u0938\u094d\u0938\u093e", "\u0ab0\u0ab8\u0acb"),
    "roasted": ("\u092d\u0941\u0928\u093e", "\u092d\u093e\u091c\u0932\u0947\u0932\u0947", "\u0ab6\u0ac7\u0a95\u0ac7\u0ab2\u0ac1\u0a82"),
    "raita": ("\u0930\u093e\u092f\u0924\u093e", "\u0915\u094b\u0936\u093f\u0902\u092c\u0940\u0930", "\u0ab0\u0abe\u0aaf\u0aa4\u0ac1\u0a82"),
    "prawn": ("\u091d\u0940\u0902\u0917\u093e", "\u0915\u094b\u0933\u0902\u092c\u0940", "\u0a9d\u0ac0\u0a82\u0a97\u0abe"),
    "prawns": ("\u091d\u0940\u0902\u0917\u0947", "\u0915\u094b\u0933\u0902\u092c\u0940", "\u0a9d\u0ac0\u0a82\u0a97\u0abe"),
    "steamed": ("\u092d\u093e\u092a \u092e\u0947\u0902 \u092a\u0915\u093e", "\u0909\u0915\u0921\u0932\u0947\u0932\u0947", "\u0aac\u0abe\u0aab\u0ac7\u0ab2\u0ac1\u0a82"),
    "ragi": ("\u0930\u093e\u0917\u0940", "\u0928\u093e\u091a\u0923\u0940", "\u0ab0\u0abe\u0a97\u0ac0"),
    "butter": ("\u092e\u0915\u094d\u0916\u0928", "\u0932\u094b\u0923\u0940", "\u0aae\u0abe\u0a96\u0aa3"),
    "biryani": ("\u092c\u093f\u0930\u092f\u093e\u0928\u0940", "\u092c\u093f\u0930\u094d\u092f\u093e\u0923\u0940", "\u0aac\u0abf\u0ab0\u0aaf\u0abe\u0aa8\u0ac0"),
    "tamarind": ("\u0907\u092e\u0932\u0940", "\u091a\u093f\u0902\u091a", "\u0a86\u0aae\u0ab2\u0ac0"),
    "mixed": ("\u092e\u093f\u0915\u094d\u0938", "\u092e\u093f\u0915\u094d\u0938", "\u0aae\u0abf\u0a95\u0acd\u0ab8"),
    "red": ("\u0932\u093e\u0932", "\u0932\u093e\u0932", "\u0ab2\u0abe\u0ab2"),
    "sugar": ("\u091a\u0940\u0928\u0940", "\u0938\u093e\u0916\u0930", "\u0a96\u0abe\u0a82\u0aa1"),
    "juice": ("\u091c\u0942\u0938", "\u0930\u0938", "\u0a9c\u0acd\u0aaf\u0ac1\u0ab8"),
    "masoor": ("\u092e\u0938\u0942\u0930", "\u092e\u0938\u0942\u0930", "\u0aae\u0ab8\u0ac2\u0ab0"),
    "beans": ("\u092c\u0940\u0928\u094d\u0938", "\u0936\u0947\u0902\u0917\u093e", "\u0aac\u0ac0\u0aa8\u0acd\u0ab8"),
    "salad": ("\u0938\u0932\u093e\u0926", "\u0915\u094b\u0936\u093f\u0902\u092c\u0940\u0930", "\u0ab8\u0ab2\u0abe\u0aa1"),
    "puri": ("\u092a\u0942\u0930\u0940", "\u092a\u0941\u0930\u0940", "\u0aaa\u0ac2\u0ab0\u0ac0"),
    "poori": ("\u092a\u0942\u0930\u0940", "\u092a\u0941\u0930\u0940", "\u0aaa\u0ac2\u0ab0\u0ac0"),
    "brinjal": ("\u092c\u0948\u0902\u0917\u0928", "\u0935\u093e\u0902\u0917\u0947", "\u0ab0\u0ac0\u0a82\u0a97\u0aa3"),
    "fresh": ("\u0924\u093e\u091c\u093e", "\u0924\u093e\u091c\u0947", "\u0aa4\u0abe\u0a9c\u0ac1\u0a82"),
    "black": ("\u0915\u093e\u0932\u093e", "\u0915\u093e\u0933\u0947", "\u0a95\u0abe\u0ab3\u0ac1\u0a82"),
    "keema": ("\u0915\u0940\u092e\u093e", "\u0916\u093f\u092e\u093e", "\u0a96\u0ac0\u0aae\u0acb"),
    "cheese": ("\u091a\u0940\u091c\u093c", "\u091a\u0940\u091c", "\u0a9a\u0ac0\u0a9d"),
    "jowar": ("\u091c\u094d\u0935\u093e\u0930", "\u091c\u094d\u0935\u093e\u0930\u0940", "\u0a9c\u0ac1\u0ab5\u0abe\u0ab0"),
    "leaf": ("\u092a\u0924\u094d\u0924\u093e", "\u092a\u093e\u0928", "\u0aaa\u0abe\u0aa8"),
    "rava": ("\u0930\u0935\u093e", "\u0930\u0935\u093e", "\u0ab0\u0ab5\u0acb"),
    "bajra": ("\u092c\u093e\u091c\u0930\u093e", "\u092c\u093e\u091c\u0930\u0940", "\u0aac\u0abe\u0a9c\u0ab0\u0ac0"),
    "chole": ("\u091b\u094b\u0932\u0947", "\u091b\u094b\u0932\u0947", "\u0a9b\u0acb\u0ab2\u0ac7"),
    "upma": ("\u0909\u092a\u092e\u093e", "\u0909\u092a\u092e\u093e", "\u0a89\u0aaa\u0aae\u0abe"),
    "apple": ("\u0938\u0947\u092c", "\u0938\u092b\u0930\u091a\u0902\u0926", "\u0ab8\u0aab\u0ab0\u0a9c\u0aa8"),
    "idli": ("\u0907\u0921\u0932\u0940", "\u0907\u0921\u0932\u0940", "\u0a88\u0aa1\u0ab2\u0ac0"),
    "peanut": ("\u092e\u0942\u0902\u0917\u092b\u0932\u0940", "\u0936\u0947\u0902\u0917\u0926\u093e\u0923\u093e", "\u0ab6\u0abf\u0a82\u0a97\u0aa6\u0abe\u0aa3\u0abe"),
    "tea": ("\u091a\u093e\u092f", "\u091a\u0939\u093e", "\u0a9a\u0abe"),
    "chai": ("\u091a\u093e\u092f", "\u091a\u0939\u093e", "\u0a9a\u0abe"),
    "coffee": ("\u0915\u0949\u092b\u093c\u0940", "\u0915\u0949\u092b\u0940", "\u0a95\u0acb\u0aab\u0ac0"),
    "lassi": ("\u0932\u0938\u094d\u0938\u0940", "\u0932\u0938\u094d\u0938\u0940", "\u0ab2\u0ab8\u0acd\u0ab8\u0ac0"),
    "buttermilk": ("\u091b\u093e\u091b", "\u0924\u093e\u0915", "\u0a9b\u0abe\u0ab6"),
    "poha": ("\u092a\u094b\u0939\u093e", "\u092a\u094b\u0939\u0947", "\u0aaa\u0acc\u0a82\u0a86"),
    "misal": ("\u092e\u093f\u0938\u0932", "\u092e\u093f\u0938\u0933", "\u0aae\u0abf\u0ab8\u0ab3"),
    "bhakri": ("\u092d\u093e\u0916\u0930\u0940", "\u092d\u093e\u0915\u0930\u0940", "\u0aad\u0abe\u0a96\u0ab0\u0ac0"),
    "khaman": ("\u0916\u092e\u0923", "\u0916\u092e\u0923", "\u0a96\u0aae\u0aa3"),
    "dhokla": ("\u0922\u094b\u0915\u0932\u093e", "\u0922\u094b\u0915\u0933\u093e", "\u0aa2\u0acb\u0a95\u0ab3\u0abe"),
    "thepla": ("\u0925\u0947\u092a\u0932\u093e", "\u0925\u0947\u092a\u0932\u093e", "\u0aa5\u0ac7\u0aaa\u0ab2\u0abe"),
    "phirni": ("\u092b\u093f\u0930\u0928\u0940", "\u092b\u093f\u0930\u0928\u0940", "\u0aab\u0abf\u0ab0\u0aa8\u0ac0"),
    "samosa": ("\u0938\u092e\u094b\u0938\u093e", "\u0938\u092e\u094b\u0938\u093e", "\u0ab8\u0aae\u0acb\u0ab8\u0abe"),
    "kachori": ("\u0915\u091a\u094c\u0930\u0940", "\u0915\u091a\u094b\u0930\u0940", "\u0a95\u0a9a\u0acb\u0ab0\u0ac0"),
    "noodles": ("\u0928\u0942\u0921\u0932\u094d\u0938", "\u0928\u0941\u0921\u0932\u094d\u0938", "\u0aa8\u0ac2\u0aa1\u0ab2\u0acd\u0ab8"),
    "corn": ("\u092e\u0915\u094d\u0915\u093e", "\u092e\u0915\u093e", "\u0aae\u0a95\u0abe\u0a88"),
    "mushroom": ("\u092e\u0936\u0930\u0942\u092e", "\u0905\u0933\u0902\u092c\u0940", "\u0aae\u0ab6\u0ab0\u0ac2\u0aae"),
    "garlic": ("\u0932\u0939\u0938\u0941\u0928", "\u0932\u0938\u0942\u0923", "\u0ab2\u0ab8\u0aa3"),
    "ginger": ("\u0905\u0926\u0930\u0915", "\u0906\u0932\u0947", "\u0a86\u0aa6\u0ac1\u0a82"),
    "lemon": ("\u0928\u0940\u0902\u092c\u0942", "\u0932\u093f\u0902\u092c\u0942", "\u0ab2\u0ac0\u0a82\u0aac\u0ac1"),
    "water": ("\u092a\u093e\u0928\u0940", "\u092a\u093e\u0923\u0940", "\u0aaa\u0abe\u0aa3\u0ac0"),
}

# Cross-language culinary word equivalents -> canonical search tokens
CULINARY_SYNONYMS = {
    "chaha": "tea chai", "chai": "tea chaha", "tea": "chai chaha",
    "bhaat": "rice chawal", "bhat": "rice chawal", "chawal": "rice bhat", "rice": "chawal bhat",
    "batata": "potato aloo", "bataka": "potato aloo", "aloo": "potato batata", "alu": "potato aloo",
    "potato": "aloo batata",
    "kanda": "onion pyaz", "pyaz": "onion kanda", "dungli": "onion pyaz", "onion": "pyaz kanda",
    "poli": "roti chapati", "chapati": "roti", "rotli": "roti", "roti": "poli chapati rotli",
    "shak": "sabzi bhaji", "shaak": "sabzi bhaji", "sabzi": "bhaji shaak", "sabji": "bhaji shaak",
    "bhaji": "sabzi shaak",
    "varan": "dal", "pappu": "dal", "dal": "varan",
    "dahi": "curd yogurt", "curd": "dahi yogurt", "yogurt": "curd dahi",
    "tup": "ghee", "ghee": "tup",
    "makkhan": "butter", "loni": "butter", "makhan": "butter",
    "anda": "egg", "ande": "egg", "indu": "egg", "indun": "egg", "egg": "anda",
    "mase": "fish", "machli": "fish", "machhi": "fish", "macchi": "fish", "fish": "machhi mase",
    "pohe": "poha", "pauva": "poha", "poha": "pohe pauva", "pauna": "poha", "ponaa": "poha", "poa": "poha",
    "pao": "pav", "paav": "pav", "pav": "pao paav",
    "lasun": "garlic", "lasan": "garlic", "lahsun": "garlic", "garlic": "lasun",
    "shenga": "peanut", "singdana": "peanut", "moongphali": "peanut", "peanut": "shengdana",
    "vatana": "peas matar", "matar": "peas", "palak": "spinach", "gajar": "carrot",
    "limbu": "lemon", "nimbu": "lemon", "amba": "mango", "keri": "mango",
    "kela": "banana", "kele": "banana", "kelu": "banana", "seb": "apple", "safarchand": "apple",
    "khobare": "coconut", "nariyal": "coconut", "nariyer": "coconut",
    "dudh": "milk", "doodh": "milk", "chaas": "buttermilk taak", "taak": "buttermilk chaas",
    "sakhar": "sugar", "khand": "sugar", "chini": "sugar", "gul": "jaggery gur", "gur": "jaggery",
}

# Roman digraph -> (Devanagari consonant, Gujarati consonant)
_CONS = [
    ("chh", "\u091b", "\u0a9b"), ("ksh", "\u0915\u094d\u0937", "\u0a95\u0acd\u0ab7"),
    ("kh", "\u0916", "\u0a96"), ("gh", "\u0918", "\u0a98"), ("ch", "\u091a", "\u0a9a"),
    ("jh", "\u091d", "\u0a9d"), ("th", "\u0925", "\u0aa5"), ("dh", "\u0927", "\u0aa7"),
    ("ph", "\u092b", "\u0aab"), ("bh", "\u092d", "\u0aad"), ("sh", "\u0936", "\u0ab6"),
    ("k", "\u0915", "\u0a95"), ("g", "\u0917", "\u0a97"), ("c", "\u091a", "\u0a9a"),
    ("j", "\u091c", "\u0a9c"), ("t", "\u0924", "\u0aa4"), ("d", "\u0926", "\u0aa6"),
    ("n", "\u0928", "\u0aa8"), ("p", "\u092a", "\u0aaa"), ("f", "\u092b", "\u0aab"),
    ("b", "\u092c", "\u0aac"), ("m", "\u092e", "\u0aae"), ("y", "\u092f", "\u0aaf"),
    ("r", "\u0930", "\u0ab0"), ("l", "\u0932", "\u0ab2"), ("v", "\u0935", "\u0ab5"),
    ("w", "\u0935", "\u0ab5"), ("s", "\u0938", "\u0ab8"), ("h", "\u0939", "\u0ab9"),
    ("z", "\u091c\u093c", "\u0a9d"), ("q", "\u0915", "\u0a95"), ("x", "\u0915\u094d\u0938", "\u0a95\u0acd\u0ab8"),
]
_VOW_INIT = [
    ("aa", "\u0906", "\u0a86"), ("ee", "\u0908", "\u0a88"), ("oo", "\u090a", "\u0a8a"),
    ("ai", "\u0910", "\u0a90"), ("au", "\u0914", "\u0a94"), ("ou", "\u0914", "\u0a94"),
    ("a", "\u0905", "\u0a85"), ("i", "\u0907", "\u0a87"), ("u", "\u0909", "\u0a89"),
    ("e", "\u090f", "\u0a8f"), ("o", "\u0913", "\u0a93"),
]
_VOW_MATRA = [
    ("aa", "\u093e", "\u0abe"), ("ee", "\u0940", "\u0ac0"), ("oo", "\u0942", "\u0ac2"),
    ("ai", "\u0948", "\u0ac8"), ("au", "\u094c", "\u0acc"), ("ou", "\u094c", "\u0acc"),
    ("a", "", ""), ("i", "\u093f", "\u0abf"), ("u", "\u0941", "\u0ac1"),
    ("e", "\u0947", "\u0ac7"), ("o", "\u094b", "\u0acb"),
]
_HALANT = ("\u094d", "\u0acd")


def _translit_word(word, idx):
    """Best-effort Roman word -> Devanagari (idx=0) or Gujarati (idx=1)."""
    w = word.lower()
    out = []
    i, prev_cons = 0, False
    n = len(w)
    while i < n:
        if prev_cons:
            matched_v = False
            for r, m_dev, m_gu in _VOW_MATRA:
                if w.startswith(r, i):
                    out.append(m_gu if idx else m_dev)
                    i += len(r)
                    prev_cons = False
                    matched_v = True
                    break
            if matched_v:
                continue
            # consonant cluster or ending consonant
            is_next_cons = any(w.startswith(rc, i) for rc, _, _ in _CONS)
            if is_next_cons and i + 1 < n:
                out.append(_HALANT[idx])
                prev_cons = False
                continue
        else:
            matched_vi = False
            for r, v_dev, v_gu in _VOW_INIT:
                if w.startswith(r, i):
                    out.append(v_gu if idx else v_dev)
                    i += len(r)
                    prev_cons = False
                    matched_vi = True
                    break
            if matched_vi:
                continue
        matched_c = False
        for rc, c_dev, c_gu in _CONS:
            if w.startswith(rc, i):
                out.append(c_gu if idx else c_dev)
                i += len(rc)
                prev_cons = True
                matched_c = True
                break
        if not matched_c:
            i += 1
            prev_cons = False
    return "".join(out)


def translate_dish_name(name, fid=""):
    """Return (name_hi, name_mr, name_gu) for any dish."""
    if fid in EXACT_DISH_NAMES:
        return EXACT_DISH_NAMES[fid]
    tokens = re.findall(r"[A-Za-z]+|[^A-Za-z]+", name)
    res = [[], [], []]
    for tok in tokens:
        if tok.isalpha():
            low = tok.lower()
            entry = WORD_GLOSSARY.get(low)
            if entry:
                for k in range(3):
                    res[k].append(entry[k])
            else:
                dev = _translit_word(low, 0)
                guj = _translit_word(low, 1)
                res[0].append(dev)
                res[1].append(dev)
                res[2].append(guj)
        else:
            for k in range(3):
                res[k].append(tok)
    return tuple("".join(r).strip() or name for r in res)


# Reverse Indic (Devanagari & Gujarati) -> phonetic Latin mapping
_DEVA_CONS = {
    0x0915: "k", 0x0916: "kh", 0x0917: "g", 0x0918: "gh", 0x0919: "n",
    0x091a: "ch", 0x091b: "chh", 0x091c: "j", 0x091d: "jh", 0x091e: "ny",
    0x091f: "t", 0x0920: "th", 0x0921: "d", 0x0922: "dh", 0x0923: "n",
    0x0924: "t", 0x0925: "th", 0x0926: "d", 0x0927: "dh", 0x0928: "n",
    0x092a: "p", 0x092b: "ph", 0x092c: "b", 0x092d: "bh", 0x092e: "m",
    0x092f: "y", 0x0930: "r", 0x0932: "l", 0x0933: "l", 0x0935: "v",
    0x0936: "sh", 0x0937: "sh", 0x0938: "s", 0x0939: "h",
    0x0958: "q", 0x0959: "kh", 0x095a: "g", 0x095b: "z", 0x095c: "d", 0x095d: "dh", 0x095e: "f",
}
_DEVA_IND_VOW = {
    0x0905: "a", 0x0906: "a", 0x0907: "i", 0x0908: "i", 0x0909: "u", 0x090a: "u",
    0x090b: "ri", 0x090e: "e", 0x090f: "e", 0x0910: "ai", 0x0911: "o", 0x0913: "o", 0x0914: "au",
}
_DEVA_MATRA = {
    0x093e: "a", 0x093f: "i", 0x0940: "i", 0x0941: "u", 0x0942: "u",
    0x0943: "ri", 0x0945: "e", 0x0946: "e", 0x0947: "e", 0x0948: "ai", 0x0949: "o", 0x094b: "o", 0x094c: "au",
}


def script_to_latin(text):
    """Transliterate Devanagari and Gujarati characters cleanly into Roman ASCII."""
    if not text:
        return ""
    out = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        cp = ord(ch)
        # Normalize Gujarati block (0x0A80..0x0AFF) to Devanagari offset (0x0900..0x097F)
        ncp = cp - 0x0180 if 0x0A80 <= cp <= 0x0AFF else cp
        if ncp in _DEVA_IND_VOW:
            out.append(_DEVA_IND_VOW[ncp])
        elif ncp in _DEVA_CONS:
            out.append(_DEVA_CONS[ncp])
            nxt = ord(text[i + 1]) if i + 1 < n else 0
            nxt_n = nxt - 0x0180 if 0x0A80 <= nxt <= 0x0AFF else nxt
            if nxt_n == 0x094d:  # halant -> suppress inherent 'a'
                i += 1
            elif nxt_n in _DEVA_MATRA:
                out.append(_DEVA_MATRA[nxt_n])
                i += 1
            elif nxt_n == 0x093c:  # nukta (e.g. ड़, ज़)
                i += 1
                nxt2 = ord(text[i + 1]) if i + 1 < n else 0
                nxt2_n = nxt2 - 0x0180 if 0x0A80 <= nxt2 <= 0x0AFF else nxt2
                if nxt2_n in _DEVA_MATRA:
                    out.append(_DEVA_MATRA[nxt2_n])
                    i += 1
                elif nxt2_n != 0x094d:
                    out.append("a")
            else:
                nxt_ch_ok = 0x0901 <= nxt_n <= 0x094c or nxt_n == 0x0902 or nxt_n == 0x0901
                # Look ahead: add 'a' unless end of word followed by nothing or anusvara handled cleanly
                if i + 1 < n and text[i + 1].isalpha():
                    out.append("a")
        elif ncp in (0x0901, 0x0902, 0x0903):
            out.append("n" if ncp in (0x0901, 0x0902) else "h")
        elif ncp in _DEVA_MATRA:
            out.append(_DEVA_MATRA[ncp])
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def norm_text(s):
    return re.sub(r"[^a-z0-9\s]", " ", (s or "").lower().replace("-", " ").replace("_", " ")).strip()


def phonetic_key(s):
    """Collapse Indian-English spelling variants into one phonetic skeleton."""
    t = norm_text(s)
    if not t:
        return ""
    for src, dst in (
        ("chh", "c"), ("ch", "c"), ("sh", "s"), ("ck", "k"), ("ph", "f"),
        ("bh", "b"), ("dh", "d"), ("th", "t"), ("kh", "k"), ("gh", "g"),
        ("jh", "j"), ("ee", "i"), ("oo", "u"), ("aa", "a"), ("ou", "o"),
        ("au", "o"), ("w", "v"), ("z", "j"), ("q", "k"),
    ):
        t = t.replace(src, dst)
    # Collapse repeated letters (panner -> paner, vadappav -> vadapav)
    t = re.sub(r"(.)\1+", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def _edit_dist_le2(a, b):
    """Fast edit distance returning 0, 1, 2, or 99 if > 2."""
    la, lb = len(a), len(b)
    if abs(la - lb) > 2:
        return 99
    if a == b:
        return 0
    if la < lb:
        a, b = b, a
        la, lb = lb, la
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * lb
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            v = min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost)
            curr[j] = v
            if v < row_min:
                row_min = v
        if row_min > 2:
            return 99
        prev = curr
    return prev[lb]


_PAREN_RE = re.compile(r"\([^)]*\)")
_PURE_PLAIN_MODS = frozenset({
    "plain", "steamed", "boiled", "cooked", "white", "simple", "fresh", "raw",
    "whole", "wheat", "regular", "classic", "basic", "homestyle", "homemade",
    "home", "style", "dry", "soft", "thin", "small", "medium", "large", "unsweetened",
})
_DERIVATIVE_HEADS = frozenset({
    "kheer", "payasam", "halwa", "ladoo", "laddu", "barfi", "burfi", "burfee",
    "bhakri", "roti", "paratha", "puri", "poori", "papad", "chivda", "sev",
    "biscuit", "cake", "cookie", "ice", "cream", "shake", "smoothie", "soup",
    "gruel", "kanji", "pej", "porridge", "dhokli", "pakora", "bhajji", "vada",
    "cutlet", "tikki", "sandwich", "burger", "pizza", "roll", "wrap", "noodles",
    "pasta", "chutney", "pickle", "achar", "jam", "syrup", "candy", "toffee",
    "mithai", "sweet", "dessert", "flour", "atta", "pav", "bhaji", "pancake",
})


def prepare_food_index(foods):
    """Attach localized names and precomputed search keys to every food dict."""
    for f in foods:
        if "name_hi" not in f or "name_mr" not in f or "name_gu" not in f:
            hi, mr, gu = translate_dish_name(f["name"], f["id"])
            f.setdefault("name_hi", hi)
            f.setdefault("name_mr", mr)
            f.setdefault("name_gu", gu)
        en = norm_text(f["name"])
        base_en = norm_text(_PAREN_RE.sub(" ", f["name"])) or en
        comp = en.replace(" ", "")
        phon = phonetic_key(f["name"])
        pcomp = phon.replace(" ", "")
        # Expand culinary synonyms into searchable bonus tokens
        syn_tokens = []
        for w in en.split():
            if w in CULINARY_SYNONYMS:
                syn_tokens.extend(CULINARY_SYNONYMS[w].split())
        f["_idx"] = {
            "en": en,
            "base_en": base_en,
            "base_words": base_en.split(),
            "comp": comp,
            "words": en.split(),
            "phon": phon,
            "pcomp": pcomp,
            "pwords": phon.split(),
            "syn": set(syn_tokens),
            "loc": " ".join(s.lower() for s in (f["name_hi"], f["name_mr"], f["name_gu"]) if s),
            "tris": {pcomp[i:i + 3] for i in range(max(0, len(pcomp) - 2))} if len(pcomp) >= 3 else {pcomp},
        }


def _match_score(f, q_raw, q_en, q_comp, q_phon, q_pcomp, q_words, q_pwords, q_syn_words, q_tris):
    idx = f["_idx"]
    en, base_en = idx["en"], idx.get("base_en") or idx["en"]
    base_words = idx.get("base_words") or idx["words"]
    comp, phon, pcomp = idx["comp"], idx["phon"], idx["pcomp"]
    words = idx["words"]

    # 1. Exact full-name or exact base-name match (ignoring parenthetical alias like "(cottage cheese)")
    if q_en and (en == q_en or comp == q_comp or base_en == q_en):
        return 1000

    # 1b. Plain / staple equivalent where query matches base_words and all other words are pure plain modifiers
    # e.g., "Plain rice (bhat)", "Steamed rice", "Boiled egg (whole, hen)", "Whole wheat roti (chapati/phulka)",
    #       "Poha (flattened rice), cooked", "Plain dosa"
    if q_words and base_words:
        n_q = len(q_words)
        n_b = len(base_words)
        # Check if q_words appears as a contiguous slice in base_words
        pos = -1
        for i in range(n_b - n_q + 1):
            if base_words[i:i + n_q] == q_words:
                pos = i
                break
        if pos != -1:
            other_words = base_words[:pos] + base_words[pos + n_q:]
            if other_words and all(w in _PURE_PLAIN_MODS for w in other_words):
                # Slight preference for "plain"/"steamed"/"boiled" before longer multi-modifier plain names
                return max(970, 990 - (len(other_words) - 1) * 6)
            # Localized script match check before non-plain preparations
            if q_raw and q_raw in idx["loc"]:
                return 960
            head_word = base_words[-1]
            # Head-noun match: dish IS a preparation of the queried food (e.g. "Jeera rice", "Lemon rice", "Palak dal", "Kanda poha")
            if pos + n_q == n_b:
                return max(905, 945 - len(other_words) * 8)
            # Prefix word match where head noun is NOT a different derivative dish (e.g. "Dal fry", "Egg bhurji", "Tea with milk")
            if pos == 0:
                if head_word in _DERIVATIVE_HEADS and head_word not in q_words:
                    return max(800, 825 - len(other_words) * 4)
                return max(870, 905 - len(other_words) * 6)
            # Mid-phrase word-boundary match
            if head_word in _DERIVATIVE_HEADS and head_word not in q_words:
                return max(790, 815 - len(other_words) * 4)
            return max(835, 860 - len(other_words) * 5)

    # 1c. Localized script match (Hindi / Marathi / Gujarati)
    if q_raw and q_raw in idx["loc"]:
        return 960

    # 1d. Parenthetical / full-name word-boundary match (e.g. "bhat" in "Plain rice (bhat)")
    if q_words and words:
        n_q = len(q_words)
        for i in range(len(words) - n_q + 1):
            if words[i:i + n_q] == q_words:
                return 855

    # 1e. Prefix of a longer word (e.g. "paneer" -> "paneer...", but avoid short 3-letter noise like "dal" -> "dalimbi")
    if q_en and (en.startswith(q_en) or comp.startswith(q_comp)):
        return 830 if len(q_en) >= 4 else 720
    if q_en and (f" {q_en}" in en or (len(q_comp) >= 5 and q_comp in comp)):
        return 790
    if q_en and len(q_en) >= 5 and q_en in en:
        return 765

    # 2. Cross-language culinary synonym match (e.g. chaha -> Tea, bhaat -> Rice, batata -> Potato)
    if q_syn_words:
        if q_syn_words & set(base_words):
            # Prefer plain/head-noun matches for synonyms too (e.g. "bhaat" -> "Plain rice (bhat)")
            if base_words and base_words[-1] in q_syn_words:
                other = base_words[:-1]
                if not other or all(w in _PURE_PLAIN_MODS for w in other):
                    return 950
                return 860
            return 780
        if q_syn_words & set(words):
            return 760
        if q_syn_words & idx["syn"]:
            return 750

    # 3. Phonetic exact / prefix / substring (panir == paneer, vadapav == vada pav, mishal pav == misal pav, chiken == chicken)
    if q_phon and (phon == q_phon or pcomp == q_pcomp):
        return 740
    if q_phon and (phon.startswith(q_phon) or pcomp.startswith(q_pcomp)):
        return 710
    if q_pwords and all(any(pw == fw or (len(pw) >= 3 and fw.startswith(pw)) for fw in idx["pwords"]) for pw in q_pwords):
        return 690
    if q_pcomp and len(q_pcomp) >= 4 and (q_pcomp in pcomp or q_phon in phon):
        return 660

    # 4. Typo-tolerant word edit distance & trigram similarity
    best_fuzzy = 0
    if q_pwords and all(len(w) >= 3 for w in q_pwords):
        matched_words = 0
        total_score = 0
        for pw in q_pwords:
            best_w = 0
            for fw in idx["pwords"]:
                if abs(len(fw) - len(pw)) > 2:
                    continue
                d = _edit_dist_le2(pw, fw)
                if d == 0:
                    best_w = 640
                    break
                if d == 1 and len(pw) >= 4:
                    best_w = max(best_w, 580)
                elif d == 2 and len(pw) >= 5:
                    best_w = max(best_w, 510)
            if best_w:
                matched_words += 1
                total_score += best_w
        if matched_words == len(q_pwords):
            sim = SequenceMatcher(None, q_pcomp, pcomp[:len(q_pcomp) + 6]).ratio()
            return max(int(total_score / len(q_pwords)), int(480 + sim * 180))
        if len(q_pwords) > 1 and matched_words > 0:
            best_fuzzy = int(total_score / len(q_pwords)) - 120

    # Whole-phrase trigram gate before SequenceMatcher for speed
    if len(q_pcomp) >= 4:
        overlap = len(q_tris & idx["tris"])
        if overlap >= max(1, len(q_tris) // 2):
            sim = SequenceMatcher(None, q_pcomp, pcomp[:len(q_pcomp) + 6]).ratio()
            if sim >= 0.74:
                best_fuzzy = max(best_fuzzy, int(350 + sim * 250))

    return best_fuzzy


def search_foods(foods, query, pref_cuisine="", diet_pref="", allergies="", diet_only=False):
    """Search ALL dishes prioritizing food-name relevance with bounded cuisine preference, typo tolerance, and 5 suggestions on miss."""
    q_orig = (query or "").strip()
    q_lat = script_to_latin(q_orig)
    q_en = norm_text(q_lat or q_orig)
    q_comp = q_en.replace(" ", "")
    q_phon = phonetic_key(q_lat or q_orig)
    q_pcomp = q_phon.replace(" ", "")
    q_words = q_en.split()
    q_pwords = q_phon.split()
    q_tris = {q_pcomp[i:i + 3] for i in range(max(0, len(q_pcomp) - 2))} if len(q_pcomp) >= 3 else {q_pcomp}
    q_syn_words = set()
    for w in q_words:
        if w in CULINARY_SYNONYMS:
            q_syn_words.update(CULINARY_SYNONYMS[w].split())

    def is_pref(f):
        if not pref_cuisine:
            return False
        return pref_cuisine in f["cuisines"]

    if not q_en and not q_orig:
        return [], []

    q_raw_low = q_orig.lower()
    scored = []
    for f in foods:
        sc = _match_score(f, q_raw_low, q_en, q_comp, q_phon, q_pcomp, q_words, q_pwords, q_syn_words, q_tris)
        if sc >= 460:
            pref = is_pref(f)
            # Bounded cuisine boost (+25): breaks ties between equally relevant matches
            # without ever overriding a substantially stronger food-name match.
            eff = sc + (25 if pref else 0)
            scored.append((-eff, -sc, 0 if pref else 1, len(f["name"]), f))

    if scored:
        scored.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
        return [x[4] for x in scored], []

    # No confident match: compute top 5 closest suggestions across full dataset
    sugg = []
    target_key = q_pcomp or q_comp
    for f in foods:
        idx = f["_idx"]
        # Fast length/trigram pre-score so fallback across 4,537 foods takes <15ms
        ov = len(q_tris & idx["tris"]) if q_tris else 0
        ld = abs(len(idx["pcomp"]) - len(target_key))
        pre = ov * 3 - ld * 0.2
        sugg.append((pre, f))
    sugg.sort(key=lambda x: -x[0])
    top_cands = [x[1] for x in sugg[:150]]
    ranked = []
    for f in top_cands:
        idx = f["_idx"]
        sim = max(
            SequenceMatcher(None, target_key, idx["pcomp"][:max(len(target_key), 10)]).ratio(),
            SequenceMatcher(None, q_en, idx["en"][:max(len(q_en), 12)]).ratio(),
        )
        ranked.append((0 if is_pref(f) else 1, -sim, len(f["name"]), f))
    ranked.sort(key=lambda x: (x[1], x[0], x[2]))
    return [], [x[3] for x in ranked[:5]]
