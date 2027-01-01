'use strict';
// Both recorded routes include the optional story picker at the end.
const themes={
  story:{a:[1501,1502,1503,1504,1505,1506,1507,1510,1511,1512],
         b:[1501,1502,1503,1504,1505,1508,1509,1510,1511,1512]},
  meet:[1601,1603,1604,1605,1606],
  ten:[13,14,15],daily:[1,2,6,7,4,8,9,10,12,13,14,15],extra:[1602,3,5,11]
};
const films={...themes.story,meet:themes.meet,daily:themes.daily};
module.exports={themes,films};
